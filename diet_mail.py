# -*- coding: utf-8 -*-
"""
从 QQ 邮箱收取 iOS 快捷指令发来的饮食邮件（主题含 Diet），
提取照片 → 调用火山方舟视觉模型估算营养 → 写入 CSV。

邮件约定（iPhone 快捷指令只需「拍摄照片 → 发送电子邮件」）：
- 主题：以 Diet 开头即可（如只写 Diet；写 Diet 早餐/午餐 也不影响餐次）
- 餐次：统一按邮件发送时间自动归类（04:30–10:30 早餐｜10:30–15:00 午餐｜15:00–21:30 晚餐｜其余 加餐）
- 照片：作为快捷指令「发送电子邮件」动作的输入（邮件附件）

输出（都在本目录）：
- 饮食记录.csv        每餐一行：日期,时间,餐次,食物摘要,估重g,热量kcal,蛋白质g,碳水g,脂肪g,原图文件,邮件ID
- 饮食每日汇总.csv    每天一行：日期,餐次条数,总热量kcal,总蛋白质g,总碳水g,总脂肪g
- 原图/               处理过的餐图（统一转成 JPEG，最长边 1100px）
- 原始返回/           AI 原始返回文本
- 错误日志.txt        处理失败记录
"""
import base64
import csv
import email
import imaplib
import io
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from email.header import decode_header
from pathlib import Path

BASE = Path(__file__).resolve().parent
# 图像库用 pip 安装：pip install pillow pillow-heif
# （没装也能跑 JPEG/PNG，只是不能自动转 HEIC）
try:
    from PIL import Image, ImageOps
    from pillow_heif import register_heif_opener

    register_heif_opener()
except Exception:  # 没装图像库也能跑 JPEG/PNG，只是不能自动转 HEIC
    Image = None

CONFIG = BASE / "config.json"
DIET_DIR = BASE  # 独立目录：脚本、配置、CSV、原图都在同一层
IMG_DIR = DIET_DIR / "原图"
RAW_DIR = DIET_DIR / "原始返回"
ERROR_LOG = DIET_DIR / "错误日志.txt"
PROCESSED = DIET_DIR / "已处理邮件.txt"
DETAIL = DIET_DIR / "饮食记录.csv"
SUMMARY = DIET_DIR / "饮食每日汇总.csv"

DEFAULT_API = "https://ark.cn-beijing.volces.com/api/v3/chat/completions"
DEFAULT_PROMPT = (
    "你是营养估算助手。识别图中这一餐的所有食物，只输出一行CSV不带表头不带解释："
    "食物摘要,估重g,热量kcal,蛋白质g,碳水g,脂肪g。食物摘要用+连接不要逗号，"
    "仔细观察食材的形态和质地，按实际食材命名，注意区分外观相近的食物（如蒸蛋和豆腐）；"
    "按可食部分估算并计入烹调油，不确定的重量按常见份量估。"
)
DETAIL_HEADER = [
    "日期", "时间", "餐次", "食物摘要", "估重g", "热量kcal",
    "蛋白质g", "碳水g", "脂肪g", "原图文件", "邮件ID",
]
TZ = timezone(timedelta(hours=8))
NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


class ArkError(Exception):
    def __init__(self, message, permanent=False):
        super().__init__(message)
        self.permanent = permanent


def decode_subject(raw):
    if not raw:
        return ""
    parts = decode_header(raw)
    out = []
    import codecs

    for chunk, enc in parts:
        if isinstance(chunk, bytes):
            try:
                codecs.lookup(enc or "utf-8")
                out.append(chunk.decode(enc or "utf-8", errors="ignore"))
            except LookupError:
                out.append(chunk.decode("utf-8", errors="ignore"))
        else:
            out.append(chunk)
    return "".join(out)


def norm(s):
    return re.sub(r"\s+", "", s or "").lower()


def is_diet_subject(subject, norm_kws):
    """主题必须以 Diet 开头（允许 Re:/Fwd: 前缀），避免把新闻邮件里的 diet 误当饮食邮件。"""
    s = re.sub(r"^(re|fw|fwd)\s*[:：]\s*", "", (subject or "").strip(), flags=re.I)
    s = norm(s)
    return any(s.startswith(k) for k in norm_kws)


def meal_from_subject(subject):
    s = (subject or "").lower()
    if any(k in s for k in ("早餐", "早饭", "breakfast")):
        return "早餐"
    if any(k in s for k in ("午餐", "午饭", "中饭", "lunch")):
        return "午餐"
    if any(k in s for k in ("晚餐", "晚饭", "dinner")):
        return "晚餐"
    if any(k in s for k in ("加餐", "零食", "夜宵", "snack")):
        return "加餐"
    return "未标注"


def meal_from_time(dt):
    """主题只写 Diet（不带餐次）时，按邮件时间自动猜餐次。
    04:30–10:30 早餐 | 10:30–15:00 午餐 | 15:00–21:30 晚餐 | 其余 加餐/夜宵"""
    hm = dt.hour * 60 + dt.minute
    if 4 * 60 + 30 <= hm < 10 * 60 + 30:
        return "早餐"
    if 10 * 60 + 30 <= hm < 15 * 60:
        return "午餐"
    if 15 * 60 <= hm < 21 * 60 + 30:
        return "晚餐"
    return "加餐"


def mail_datetime(msg, subject):
    """优先用邮件 Date 头（转到北京时间）；主题里写了日期则用主题日期。"""
    dt = None
    raw = msg.get("Date")
    if raw:
        try:
            dt = email.utils.parsedate_to_datetime(raw)
        except Exception:
            dt = None
    if dt is None:
        dt = datetime.now(TZ)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    else:
        dt = dt.astimezone(TZ)
    m = re.search(r"(20\d{2})\s*[-_/.年]\s*(\d{1,2})\s*[-_/.月]\s*(\d{1,2})", subject or "")
    if m:
        try:
            dt = dt.replace(year=int(m.group(1)), month=int(m.group(2)), day=int(m.group(3)))
        except ValueError:
            pass
    return dt


IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif", ".bmp", ".tif", ".tiff")


def extract_images(msg):
    out = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = (part.get_content_type() or "").lower()
        fn = part.get_filename() or ""
        if ctype.startswith("image/") or fn.lower().endswith(IMG_EXT):
            data = part.get_payload(decode=True)
            if data:
                out.append((fn or "photo", ctype, data))
    return out


def prepare_image(data, ctype=""):
    """把任意格式餐图转成 JPEG（最长边 1100px），减少上传体积和 token。"""
    if Image is None:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return data, "image/png"
        return data, "image/jpeg"
    try:
        im = Image.open(io.BytesIO(data))
        im = ImageOps.exif_transpose(im)
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        im.thumbnail((1100, 1100))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=88)
        return buf.getvalue(), "image/jpeg"
    except Exception as e:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return data, "image/png"
        if data[:2] == b"\xff\xd8":
            return data, "image/jpeg"
        raise ArkError(f"照片无法识别或转换失败：{e}", permanent=True)


def call_ark(img_bytes, mime, cfg):
    key = (cfg.get("方舟APIKey") or "").strip()
    model = (cfg.get("方舟模型") or "").strip()
    if not key or not model:
        raise ArkError("config.json 缺少 方舟APIKey / 方舟模型", permanent=True)
    url = cfg.get("方舟接口") or DEFAULT_API
    prompt = cfg.get("饮食提示词") or DEFAULT_PROMPT
    b64 = base64.b64encode(img_bytes).decode("ascii")
    body = {
        "model": model,
        "thinking": {"type": "disabled"},
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                    {"type": "text", "text": prompt},
                ],
            }
        ],
        "temperature": 0.1,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    raw = None
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:300]
            permanent = e.code != 429 and e.code < 500
            last = ArkError(f"方舟接口 HTTP {e.code}：{detail}", permanent=permanent)
            if permanent:
                raise last
        except Exception as e:
            # 网络偶发抖动（getaddrinfo failed），重试 3 次
            last = ArkError(f"方舟接口网络错误：{e}", permanent=False)
        if attempt < 2:
            time.sleep(3)
    if raw is None:
        raise last
    try:
        data = json.loads(raw)
        content = data["choices"][0]["message"]["content"]
    except Exception:
        raise ArkError(f"方舟返回格式异常：{raw[:200]}", permanent=False)
    return "" if content is None else str(content)


def parse_nutrition(text):
    """从 AI 返回里找到一行 6 列的 CSV：食物摘要,估重g,热量kcal,蛋白质g,碳水g,脂肪g"""
    if not text or not text.strip():
        return None
    for line in text.replace("```", "").replace("\r", "\n").splitlines():
        line = line.strip().strip('"').strip()
        if not line:
            continue
        line = line.replace("，", ",")
        try:
            fields = next(csv.reader([line]))
        except Exception:
            continue
        fields = [f.strip() for f in fields]
        if len(fields) < 6 or not fields[0]:
            continue
        nums = []
        ok = True
        for f in fields[1:6]:
            m = NUM_RE.search(f)
            if not m:
                ok = False
                break
            nums.append(float(m.group(0)))
        if not ok:
            continue
        return {
            "food": fields[0],
            "weight": nums[0],
            "kcal": nums[1],
            "protein": nums[2],
            "carb": nums[3],
            "fat": nums[4],
        }
    return None


def fmt_num(x):
    x = round(float(x), 1)
    return str(int(x)) if abs(x - int(x)) < 1e-9 else f"{x:.1f}"


def to_num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return 0.0


def load_rows():
    if not DETAIL.exists():
        return []
    with DETAIL.open("r", encoding="utf-8-sig", newline="") as f:
        return [dict(r) for r in csv.DictReader(f) if r.get("日期")]


def save_rows(rows):
    DIET_DIR.mkdir(parents=True, exist_ok=True)
    rows.sort(key=lambda r: (r.get("日期", ""), r.get("时间", "")))
    with DETAIL.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=DETAIL_HEADER, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    days = {}
    for r in rows:
        d = days.setdefault(r["日期"], {"n": 0, "kcal": 0.0, "p": 0.0, "c": 0.0, "f": 0.0})
        d["n"] += 1
        d["kcal"] += to_num(r.get("热量kcal"))
        d["p"] += to_num(r.get("蛋白质g"))
        d["c"] += to_num(r.get("碳水g"))
        d["f"] += to_num(r.get("脂肪g"))
    with SUMMARY.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["日期", "餐次条数", "总热量kcal", "总蛋白质g", "总碳水g", "总脂肪g"])
        for day in sorted(days):
            d = days[day]
            w.writerow([day, d["n"], fmt_num(d["kcal"]), fmt_num(d["p"]), fmt_num(d["c"]), fmt_num(d["f"])])


def append_error(subject, message):
    try:
        DIET_DIR.mkdir(parents=True, exist_ok=True)
        with ERROR_LOG.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | {subject} | {message}\n")
    except Exception:
        pass


def load_processed():
    """本地记录已处理过的邮件 Message-ID：不依赖邮件的未读状态（邮件被手机点开也算已读）。"""
    if not PROCESSED.exists():
        return set()
    return {line.strip() for line in PROCESSED.read_text(encoding="utf-8").splitlines() if line.strip()}


def save_processed(ids):
    try:
        DIET_DIR.mkdir(parents=True, exist_ok=True)
        PROCESSED.write_text("\n".join(sorted(ids)) + ("\n" if ids else ""), encoding="utf-8")
    except Exception:
        pass


def process_message(msg, cfg, rows):
    """处理一封饮食邮件。成功返回 (\"ok\", 新行)；已存在返回 (\"duplicate\", None)。"""
    subject = decode_subject(msg.get("Subject", ""))
    mid = (msg.get("Message-ID") or "").strip()
    if mid and any(r.get("邮件ID") == mid for r in rows):
        return "duplicate", None

    dt = mail_datetime(msg, subject)
    # 餐次统一按邮件时间自动归类（即使旧快捷指令的主题里还带着“早餐”也不受影响）
    meal = meal_from_time(dt)
    imgs = extract_images(msg)
    if not imgs:
        raise ArkError("邮件里没有找到照片（快捷指令里要确认照片接进了发送电子邮件）", permanent=True)
    _fn, _ctype, data = max(imgs, key=lambda x: len(x[2]))
    jpg, mime = prepare_image(data, _ctype)
    content = call_ark(jpg, mime, cfg)
    nut = parse_nutrition(content)
    if not nut:
        raise ArkError(f"AI 返回无法解析：{content[:120]!r}", permanent=True)

    IMG_DIR.mkdir(parents=True, exist_ok=True)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    stem = f"{dt.strftime('%Y-%m-%d')}_{meal}_{dt.strftime('%H%M%S')}"
    img_path = IMG_DIR / f"{stem}.jpg"
    i = 1
    while img_path.exists():
        i += 1
        img_path = IMG_DIR / f"{stem}_{i}.jpg"
    img_path.write_bytes(jpg)
    (RAW_DIR / f"{stem}.txt").write_text(content, encoding="utf-8")

    row = {
        "日期": dt.strftime("%Y-%m-%d"),
        "时间": dt.strftime("%H:%M:%S"),
        "餐次": meal,
        "食物摘要": nut["food"],
        "估重g": fmt_num(nut["weight"]),
        "热量kcal": fmt_num(nut["kcal"]),
        "蛋白质g": fmt_num(nut["protein"]),
        "碳水g": fmt_num(nut["carb"]),
        "脂肪g": fmt_num(nut["fat"]),
        "原图文件": str(img_path.relative_to(BASE)).replace("\\", "/"),
        "邮件ID": mid,
    }
    rows.append(row)
    return "ok", row


def main():
    if not CONFIG.exists():
        print("[!] 缺少 config.json")
        sys.exit(1)
    cfg = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    user = cfg["邮箱地址"]
    pwd = cfg["授权码"]
    host = cfg.get("IMAP服务器", "imap.qq.com")
    kw_cfg = cfg.get("饮食主题关键词", "Diet")
    keywords = kw_cfg if isinstance(kw_cfg, list) else [kw_cfg]
    norm_kws = [norm(k) for k in keywords if norm(k)]
    if not norm_kws:
        norm_kws = ["diet"]

    DIET_DIR.mkdir(parents=True, exist_ok=True)
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    RAW_DIR.mkdir(parents=True, exist_ok=True)

    mail = None
    last_err = None
    for attempt in range(3):
        try:
            mail = imaplib.IMAP4_SSL(host)
            mail.login(user, pwd)
            break
        except Exception as e:
            last_err = e
            mail = None
            if attempt < 2:
                time.sleep(3)
    if mail is None:
        raise last_err

    rows = load_rows()
    processed = load_processed()
    processed.update(r.get("邮件ID", "") for r in rows if r.get("邮件ID"))
    new_rows = 0
    ok_mails = 0
    errors = []

    # 不按 UNSEEN 搜：手机 Mail/QQ 点开邮件会变已读，按本地已处理 ID 判断更稳
    for folder in ("INBOX",):
        try:
            typ, _ = mail.select(folder)
            if typ != "OK":
                continue
        except Exception:
            continue
        ids = set()
        for kw in keywords:
            try:
                typ, data = mail.search(None, f'(SUBJECT "{kw}")')
            except Exception:
                continue
            if data and data[0]:
                ids.update(data[0].split())
        ids = sorted(ids, key=lambda x: int(x))
        for imap_id in ids:
            try:
                typ, d = mail.fetch(imap_id, "(RFC822)")
            except Exception as e:
                errors.append(f"取信失败：{e}")
                continue
            if not d or not d[0] or not isinstance(d[0][1], bytes):
                continue
            raw_bytes = d[0][1]
            msg = email.message_from_bytes(raw_bytes)
            subject = decode_subject(msg.get("Subject", ""))
            if not is_diet_subject(subject, norm_kws):
                continue
            import hashlib
            msg_id = (msg.get("Message-ID") or "").strip() or "sha1:" + hashlib.sha1(raw_bytes).hexdigest()
            if msg_id in processed:
                continue
            try:
                status, row = process_message(msg, cfg, rows)
                processed.add(msg_id)
                save_processed(processed)
                ok_mails += 1
                if status == "ok":
                    new_rows += 1
                    save_rows(rows)
                    print(f"[✓] 饮食：{row['日期']} {row['餐次']} {row['食物摘要']} "
                          f"{row['热量kcal']}kcal（蛋白 {row['蛋白质g']}g）")
                try:
                    mail.store(imap_id, "+FLAGS", "(\\Seen)")
                except Exception:
                    pass
            except ArkError as e:
                errors.append(f"{subject}：{e}")
                append_error(subject, str(e))
                print(f"[!] 饮食处理失败：{subject}：{e}")
                if e.permanent:
                    processed.add(msg_id)
                    save_processed(processed)
                    try:
                        mail.store(imap_id, "+FLAGS", "(\\Seen)")
                    except Exception:
                        pass
            except Exception as e:
                errors.append(f"{subject}：{e}")
                append_error(subject, repr(e))
                print(f"[!] 饮食处理异常：{subject}：{e}")

    mail.logout()
    if new_rows:
        save_rows(rows)
    if ok_mails or errors:
        print(f"[✓] 饮食本轮：成功 {ok_mails} 封（新增 {new_rows} 餐），失败 {len(errors)} 封；累计 {len(rows)} 餐。")
    else:
        print("[i] 饮食：没有新的饮食邮件。")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"[!] 饮食拉取失败：{e}", file=sys.stderr)
        raise
