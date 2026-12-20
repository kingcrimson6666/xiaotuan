"""Internal planning and versioned drafts. No network or external side effects."""
import hashlib
import re
from datetime import timedelta

from .scheduling import WEEKDAY, day_of, instant, iso, wall


def busy_days(text, now):
    if not re.search("出差|全天开会|全天没空", text) or re.search("不出差|取消|不用", text):
        return []
    days = [day_of(m[0], now) for m in WEEKDAY.finditer(text)]
    if not days:
        days = [day_of(text, now)]
    if len(days) == 2 and re.search("到|至", text):
        days = [days[0] + timedelta(days=i) for i in range((days[1] - days[0]).days + 1)]
    return [day.date().isoformat() for day in days if day]


def plan(item, unavailable, now):
    if not item["due_at"]:
        return []
    deadline = instant(item["due_at"])
    candidate = deadline
    for _ in range(32):
        stamp = candidate.date().isoformat()
        if candidate.weekday() < 5 and stamp not in unavailable:
            for hour in (13, 9):
                start = wall(candidate, hour, 0)
                if start >= now and start + timedelta(hours=item["hours"]) <= deadline:
                    return [f"建议 {iso(start)} 开始准备，预留 {item['hours']} 小时。仅核对了已知安排。"]
        candidate -= timedelta(days=1)
        if candidate.date() < now.date():
            break
    return ["已知空档不足，请选择缩减范围或调整期限。"]


def draft(item, source_id, material=""):
    if not item["prepare"]:
        return False
    if material:
        item["material"] = material
    facts = item.get("facts", [])
    key = hashlib.sha256(str((item["title"], item["due_at"], facts, item["material"])).encode()).hexdigest()
    if any(artifact["key"] == key for artifact in item["artifacts"]):
        return False
    paragraphs = [f"{item['title']}（内部草稿）"]
    if item["recipient"]:
        paragraphs.append(f"{item['recipient']}，您好。请审阅以下材料。")
    if item["due_at"]:
        paragraphs.append(f"计划交付时间 {item['due_at']}。")
    if facts:
        paragraphs.append("已确认的费用明细\n" + "\n".join("• " + line for line in facts))
    if item["material"]:
        paragraphs.append(f"已知资料　{item['material']}")
        item["gap"] = "请核对数据和最终版本"
    paragraphs.append(f"待补充　{item['gap']}。")
    item["draft"] = "\n".join(paragraphs)
    item["artifacts"].append({"key": key, "source_id": source_id, "body": item["draft"],
                              "version": len(item["artifacts"]) + 1})
    return True
