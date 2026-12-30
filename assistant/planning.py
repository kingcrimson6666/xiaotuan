"""Internal planning and versioned drafts. No network or external side effects."""
import hashlib
import re
from bisect import bisect_left, insort
from datetime import timedelta

from .scheduling import duration, instant, iso, wall, zone_for


def effort(text):
    match = re.search(r"(?:准备|预留|预计|耗时|估计)(?:需要?|耗时|约|大概|要)?\s*"
                      r"(半天|一天|[\d一二两三四五六七八九十半个]+(?:小时|分钟|刻钟))", text)
    if not match or match[1] == "半天":
        return 4
    if match[1] == "一天":
        return 8
    try:
        return max(1, duration(match[1])) / 60
    except ValueError:
        return 4


def _merged(spans):
    result = []
    for start, end in sorted(spans):
        if result and result[-1][1] >= start:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


def _slot(item, busy, now):
    zone = zone_for(item["timezone"])
    deadline = instant(item["due_at"]).astimezone(zone)
    amount = timedelta(hours=item["hours"])
    if amount > timedelta(hours=8):
        return None
    candidate = deadline
    # Use two four-hour work blocks. A longer estimate explicitly requests a full day.
    blocks = ((13, 17), (9, 13)) if item["hours"] <= 4 else ((9, 17),)
    for _ in range(32):
        if candidate.weekday() < 5:
            for lo, hi in blocks:
                start = wall(candidate, lo, 0)
                end = min(deadline, wall(candidate, hi, 0))
                while start + amount <= end:
                    if start >= now:
                        slot = (start.timestamp(), (start + amount).timestamp())
                        idx = bisect_left(busy, (slot[1],))
                        if not idx or busy[idx - 1][1] <= slot[0]:
                            insort(busy, slot)
                            return start, start + amount
                    start += timedelta(minutes=15)
        candidate -= timedelta(days=1)
        if candidate.date() < now.astimezone(zone).date():
            break
    return None


def proposals(items, spans, now):
    """In-memory reservations only. A suggestion never becomes an event or reminder."""
    busy = _merged(spans)
    ordered = sorted(items, key=lambda row: (instant(row["due_at"]), not row.get("priority"),
                                             row["created_at"], row["id"]))
    for item in ordered:
        slot = _slot(item, busy, now)
        if slot:
            start, end = slot
            hours = f"{item['hours']:g} 小时" if item["hours"] % 1 == 0 else f"{round(item['hours'] * 60)} 分钟"
            plan = [f"建议 {iso(start)} 开始准备，预留 {hours}。仅核对了已知安排。"]
            yield item, plan, (iso(start), iso(end))
        else:
            yield item, ["已知空档不足，请选择缩减范围或调整期限。"], (None, None)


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
    if item.get("checklist"):
        paragraphs.extend("• " + line for line in item["checklist"])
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
