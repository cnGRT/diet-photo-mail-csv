# -*- coding: utf-8 -*-
"""饮食食物种类统计。

口径：
- 以「食物摘要」为来源，按 + 切分；复合菜拆主要食材。
- 鸡肉（鸡腿/鸡翅根/鸡胸肉/鸡丝/鸡块/白切）合并为「鸡肉」；肉末/肉丸合并为「猪肉」。
- 纯油、水、清汤不计；同餐同一归一食物只计 1 次。
- 未收录的片段先做保守清洗并标记「待复核」，不静默丢弃。

映射表（ALIAS_MAP / CATEGORY_MAP / STRICT_*）是示例，按你自己的饮食记录补充。
"""
from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

ALIAS_MAP = {
    "玉米段": ["玉米"], "蒸玉米段": ["玉米"], "煮白玉米": ["玉米"],
    "馒头": ["馒头"], "白馒头": ["馒头"], "馒头1个": ["馒头"],
    "蒸红薯": ["红薯"], "蒸红薯1块": ["红薯"],
    "鸡蛋": ["鸡蛋"], "鸡蛋3个": ["鸡蛋"], "煮鸡蛋3个": ["鸡蛋"],
    "水煮蛋": ["鸡蛋"], "水煮鸡蛋3个": ["鸡蛋"], "煎荷包蛋": ["鸡蛋"],
    "米饭": ["米饭"], "白米饭": ["米饭"],
    "肉末蒸蛋": ["猪肉", "鸡蛋"], "肉末": ["猪肉"],
    "葱花蒸肉丸": ["葱", "猪肉"],
    "炒花菜": ["花菜"], "爆炒花菜": ["花菜"], "清炒花菜": ["花菜"],
    "西兰花": ["西兰花"],
    "卤鸡腿": ["鸡肉"], "白切鸡肉": ["鸡肉"], "红烧鸡翅根": ["鸡肉"],
    "即食鸡胸肉": ["鸡肉"], "鸡丝": ["鸡肉"], "炖鸡块": ["鸡肉"],
    "番茄汤": ["番茄"], "番茄炒蛋": ["番茄", "鸡蛋"],
    "番茄炒鸡蛋": ["番茄", "鸡蛋"], "番茄蛋花汤": ["番茄", "鸡蛋"],
    "清炒莲藕片": ["莲藕"], "黄瓜炒胡萝卜": ["黄瓜", "胡萝卜"],
    "清炒瓜片": ["瓜片（未指明）"], "紫菜蛋花汤": ["紫菜", "鸡蛋"],
    "清炒绿叶菜": ["青菜"], "青菜汤": ["青菜"], "炒青菜": ["青菜"],
    "清汤": [], "烹调红油": [],
    "葱花": ["葱"], "青椒烧豆腐": ["青椒", "豆腐"], "红烧豆腐": ["豆腐"],
    "芹菜炒黄豆芽": ["芹菜", "黄豆芽"], "香芹段": ["芹菜"],
    "黄豆芽": ["黄豆芽"], "苹果": ["苹果"], "复合乳清蛋白粉": ["乳清蛋白粉"],
    "清炒娃娃菜": ["娃娃菜"], "菠菜炒鸡蛋": ["菠菜", "鸡蛋"],
    "土豆胡萝卜毛豆烧牛肉": ["土豆", "胡萝卜", "毛豆", "牛肉"],
    "紫薯馒头1个": ["紫薯馒头"], "粗圆鲜面条": ["面条"],
    "白菜炒木耳": ["白菜", "木耳"], "白菜汤": ["白菜"],
    "煎鸡蛋": ["鸡蛋"], "芹菜炒香干": ["芹菜", "香干"],
    "土豆毛豆烧牛肉": ["土豆", "毛豆", "牛肉"],
    "青菜蛋花汤": ["青菜", "鸡蛋"],
}

CATEGORY_MAP = {
    "鸡蛋": "蛋类", "米饭": "谷物主食", "鸡肉": "禽肉", "红薯": "薯类",
    "馒头": "谷物主食", "青菜": "蔬菜", "番茄": "蔬菜", "玉米": "谷物主食",
    "花菜": "蔬菜", "猪肉": "畜肉", "胡萝卜": "蔬菜", "葱": "香辛配料",
    "豆腐": "豆制品", "芹菜": "蔬菜", "西兰花": "蔬菜", "莲藕": "蔬菜",
    "黄瓜": "蔬菜", "瓜片（未指明）": "蔬菜", "紫菜": "菌藻", "青椒": "蔬菜",
    "黄豆芽": "豆类", "苹果": "水果", "乳清蛋白粉": "营养补充剂",
    "娃娃菜": "蔬菜", "菠菜": "蔬菜", "土豆": "薯类", "毛豆": "豆类",
    "牛肉": "畜肉", "紫薯馒头": "谷物主食", "面条": "谷物主食",
    "白菜": "蔬菜", "木耳": "菌藻", "香干": "豆制品",
}

STRICT_ALIAS_MAP = {
    **ALIAS_MAP,
    "卤鸡腿": ["鸡腿"],
    "白切鸡肉": ["白切鸡肉"],
    "红烧鸡翅根": ["鸡翅根"],
    "即食鸡胸肉": ["鸡胸肉"],
    "鸡丝": ["鸡丝"],
    "炖鸡块": ["鸡块"],
    "肉末蒸蛋": ["肉末", "鸡蛋"],
    "肉末": ["肉末"],
    "葱花蒸肉丸": ["葱", "肉丸"],
}

STRICT_CATEGORY_MAP = {
    **CATEGORY_MAP,
    "鸡腿": "禽肉", "白切鸡肉": "禽肉", "鸡翅根": "禽肉",
    "鸡胸肉": "禽肉", "鸡丝": "禽肉", "鸡块": "禽肉",
    "肉末": "畜肉", "肉丸": "畜肉",
}

EXCLUDE = {"油", "水", "盐", "糖", "酱油", "醋", "清汤", "烹调红油"}

COOK_PREFIX = re.compile(
    r"^(?:即食|水煮|清炒|爆炒|红烧|清蒸|蒸|煮|炒|卤|白切|炖|煎|香|鲜|粗圆|白)+"
)
QUANTITY_SUFFIX = re.compile(r"(?:\d+(?:\.\d+)?\s*(?:个|块|片|段|克|g|ml)|1块|1个)$", re.I)


def _clean_fragment(fragment: str) -> str:
    text = fragment.strip()
    text = re.sub(r"\s+", "", text)
    text = QUANTITY_SUFFIX.sub("", text)
    text = COOK_PREFIX.sub("", text)
    return text.strip("+、，,；; ")


def _fallback_items(fragment: str, strict: bool = False) -> tuple[list[str], str]:
    """未收录片段的保守归一；返回 (食物列表, 处理说明)。"""
    if fragment in EXCLUDE:
        return [], "纯调味料/水/清汤，按口径剔除"
    text = _clean_fragment(fragment)
    if not text:
        return [], "清洗后为空"
    if text in EXCLUDE:
        return [], "纯调味料/水/清汤，按口径剔除"

    items: list[str] = []
    # 只对高置信度的常见蛋菜做复合拆分，其余保守记为一项。
    egg = re.search(r"(?:炒|蒸|蛋花汤|鸡蛋|水煮蛋|煮蛋)", text)
    if egg and "蛋" in text:
        prefix = text[: egg.start()].strip("炒蒸汤")
        if prefix and prefix not in {"鸡", "肉"}:
            items.append(prefix)
        items.append("鸡蛋")
    elif "鸡" in text:
        items.append(text if strict else "鸡肉")
    elif any(k in text for k in ("肉末", "肉丸", "猪肉")):
        items.append(text if strict else "猪肉")
    else:
        items.append(text)
    return list(dict.fromkeys(items)), "未收录片段，已做保守归一，建议复核"


def normalize_fragment(fragment: str, strict: bool = True) -> tuple[list[str], str]:
    fragment = fragment.strip()
    mapping = STRICT_ALIAS_MAP if strict else ALIAS_MAP
    if fragment in mapping:
        return mapping[fragment], "规则映射"
    return _fallback_items(fragment, strict=strict)


def read_records(csv_path: Path) -> list[dict]:
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def analyze(csv_path: Path, strict: bool = True) -> dict:
    records = read_records(csv_path)
    enriched = []
    review_rows = []
    for row in records:
        items: list[str] = []
        for fragment in (row.get("食物摘要") or "").split("+"):
            if not fragment.strip():
                continue
            normalized, reason = normalize_fragment(fragment, strict=strict)
            if reason.startswith("未收录"):
                review_rows.append({
                    "日期": row.get("日期", ""),
                    "时间": row.get("时间", ""),
                    "原文片段": fragment.strip(),
                    "暂定归一": "、".join(normalized),
                    "原因": reason,
                })
            items.extend(normalized)
        items = list(dict.fromkeys(items))
        enriched.append({**row, "归一食物": items})

    food_meal_count = Counter()
    food_days = defaultdict(set)
    first_seen = {}
    daily = defaultdict(lambda: {"餐次数": 0, "食物": set()})
    cumulative = set()
    daily_rows = []
    reached_25 = None
    food_25 = None

    for row in sorted(enriched, key=lambda r: (r.get("日期", ""), r.get("时间", ""))):
        day = row["日期"]
        daily[day]["餐次数"] += 1
        for food in row["归一食物"]:
            food_meal_count[food] += 1
            food_days[food].add(day)
            first_seen.setdefault(food, day)
            daily[day]["食物"].add(food)
            if len(cumulative) < 25:
                cumulative.add(food)
                if len(cumulative) == 25:
                    reached_25 = day
                    food_25 = food

    cumulative = set()
    for day in sorted(daily):
        before = len(cumulative)
        cumulative.update(daily[day]["食物"])
        daily_rows.append({
            "日期": day,
            "餐次数": daily[day]["餐次数"],
            "当日食物种数": len(daily[day]["食物"]),
            "当日新增": len(cumulative) - before,
            "累计种类": len(cumulative),
            "食物列表": "、".join(sorted(daily[day]["食物"])),
        })

    food_rows = []
    for rank, (food, count) in enumerate(sorted(
        food_meal_count.items(), key=lambda kv: (-kv[1], first_seen[kv[0]], kv[0])
    ), 1):
        food_rows.append({
            "排名": rank,
            "食物": food,
            "类别": (STRICT_CATEGORY_MAP if strict else CATEGORY_MAP).get(food, "其他/待分类"),
            "出现次数": count,
            "出现天数": len(food_days[food]),
            "首次出现": first_seen[food],
        })

    weeks = defaultdict(lambda: {"days": set(), "meals": 0, "foods": set()})
    for row in enriched:
        d = date.fromisoformat(row["日期"])
        y, w, _ = d.isocalendar()
        key = f"{y}-W{w:02d}"
        weeks[key]["days"].add(row["日期"])
        weeks[key]["meals"] += 1
        weeks[key]["foods"].update(row["归一食物"])
    week_rows = []
    for key in sorted(weeks):
        value = weeks[key]
        week_rows.append({
            "周": key,
            "采集日数": len(value["days"]),
            "餐次数": value["meals"],
            "食物种数": len(value["foods"]),
            "是否达到25种": "是" if len(value["foods"]) >= 25 else "否",
        })

    return {
        "strict": strict,
        "records": enriched,
        "daily": daily_rows,
        "foods": food_rows,
        "weeks": week_rows,
        "review": review_rows,
        "distinct_count": len(food_meal_count),
        "reached_25": reached_25,
        "food_25": food_25,
        "collection_days": len(daily),
        "meal_count": len(enriched),
    }


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def write_outputs(result: dict, out_dir: Path, merged_result: dict | None = None) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "foods": out_dir / "食物清单.csv",
        "foods_merged": out_dir / "食物清单（合并口径）.csv",
        "daily": out_dir / "每日食物种类.csv",
        "weeks": out_dir / "食物种类周汇总.csv",
        "review": out_dir / "待复核食物.csv",
        "summary": out_dir / "食物种类统计.md",
    }
    _write_csv(paths["foods"], ["排名", "食物", "类别", "出现次数", "出现天数", "首次出现"], result["foods"])
    if merged_result is not None:
        _write_csv(paths["foods_merged"], ["排名", "食物", "类别", "出现次数", "出现天数", "首次出现"], merged_result["foods"])
    _write_csv(paths["daily"], ["日期", "餐次数", "当日食物种数", "当日新增", "累计种类", "食物列表"], result["daily"])
    _write_csv(paths["weeks"], ["周", "采集日数", "餐次数", "食物种数", "是否达到25种"], result["weeks"])
    _write_csv(paths["review"], ["日期", "时间", "原文片段", "暂定归一", "原因"], result["review"])

    lines = [
        "# 饮食食物种类统计", "",
        f"> 自动生成：{date.today().isoformat()} ｜ 覆盖 {result['collection_days']} 个采集日 / {result['meal_count']} 餐 ｜ 缺测日不补 0", "",
        "## 结论", "",
        f"- 严格不同种合计 **{result['distinct_count']} 种**，是否达到 25 种：**{'是' if result['distinct_count'] >= 25 else '否'}**。",
    ]
    if merged_result is not None:
        lines.append(f"- 合并口径（鸡肉各部位/肉末肉丸不拆）为 **{merged_result['distinct_count']} 种**，仅作对照，主口径以严格不同种为准。")
    if result["reached_25"]:
        lines.append(f"- 累计第 25 种：**{result['reached_25']} · {result['food_25']}**。")
    lines += [
        "", "## 每日食物种类", "",
        "| 日期 | 餐次 | 当日种类 | 当日新增 | 累计种类 |", "|---|---:|---:|---:|---:|",
    ]
    for row in result["daily"]:
        lines.append(f"| {row['日期']} | {row['餐次数']} | {row['当日食物种数']} | {row['当日新增']} | {row['累计种类']} |")
    lines += [
        "", "## 完整食物清单", "",
        "| 排名 | 食物 | 类别 | 出现次数 | 出现天数 | 首次出现 |", "|---:|---|---|---:|---:|---|",
    ]
    for row in result["foods"]:
        lines.append(f"| {row['排名']} | {row['食物']} | {row['类别']} | {row['出现次数']} | {row['出现天数']} | {row['首次出现']} |")
    lines += [
        "", "## 计数规则", "",
        "- 主口径为严格不同种：鸡腿、白切鸡肉、鸡翅根、鸡胸肉、鸡丝、鸡块分别计；肉末与肉丸分别计。",
        "- 同一食材的不同做法仍合并（如各种鸡蛋→鸡蛋、米饭/白米饭→米饭）；复合菜拆主要食材。",
        "- 纯油、水、清汤不计；同餐同一食物只计 1 次。",
        "- 未收录片段保守归一并写入 `待复核食物.csv`，需人工确认后补进 `food_variety.py` 的 `STRICT_ALIAS_MAP`。",
        "- 仅统计有采集的日期；缺测日不补 0。",
    ]
    paths["summary"].write_text("\n".join(lines) + "\n", encoding="utf-8")
    return paths


if __name__ == "__main__":
    base = Path(__file__).resolve().parent
    result = analyze(base / "饮食记录.csv", strict=True)
    merged_result = analyze(base / "饮食记录.csv", strict=False)
    outputs = write_outputs(result, base, merged_result=merged_result)
    print(f"[OK] 食物种类 {result['distinct_count']} 种；达到25种={result['distinct_count'] >= 25}")
    for path in outputs.values():
        print(path)
