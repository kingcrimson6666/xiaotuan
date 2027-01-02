"""Local, read-only personal reports. Every statement retains its own source IDs."""
import re
from collections import defaultdict
from datetime import timedelta

from . import agenda, items, memory, memory_facets, progress
from .memory_rules import sanitize
from .scheduling import instant

LABELS = {"day": "今日简报", "evening": "今日晚报", "week": "本周回顾", "month": "本月回顾",
          "quarter": "本季回顾", "year": "年度回顾"}
_EXCLUDED = re.compile(r"联调|测试编号|核验编号|只(?:需|要)?回复|仅回复|会话回顾 · |今日简报|今日晚报|本周回顾|"
                       r"年度回顾|本季回顾|本月回顾|^收到[了。！]?$|假设|如果|示例|举例|引用")
NOISE = re.compile(_EXCLUDED.pattern + r"|[?？]")
MONEY = re.compile(r"(?:¥|￥)?\s*([1-9]\d{0,8})\s*(?:元|人民币)")


def _start(period, now):
    if period not in LABELS:
        raise ValueError("不支持的简报区间")
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "week":
        return day - timedelta(days=day.weekday())
    if period == "month":
        return day.replace(day=1)
    if period == "quarter":
        return day.replace(month=((day.month - 1) // 3) * 3 + 1, day=1)
    if period == "year":
        return day.replace(month=1, day=1)
    return day


def _facts(db, account, start, now):
    """Use the long record only while its memory entry is eligible and uncorrected."""
    has_records = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='records'").fetchone()
    for fact in memory.iter_current(db, account, now, since=start):
        if not start <= instant(fact["at"]) <= now:
            continue
        text = fact["text"]
        if has_records:
            row = db.execute("SELECT text,kind FROM records WHERE account=? AND id=? AND conversation_id=?",
                             (account, fact["source_id"], fact["cid"])).fetchone()
            if not row or row[1] not in {"message", "history", "result", "native_receipt"}:
                continue
            if fact["revision"] == 1:
                if _EXCLUDED.search(row[0]):
                    continue
                # Only expand a truncated answer. An extracted user statement
                # must not be turned back into the surrounding question or plan.
                if fact["role"] == "assistant" and len(text) == 2000 and row[0].strip().startswith(text):
                    text = row[0]
        if NOISE.search(text) or memory.forbidden(db, account, fact["cid"], fact["source_id"], text, as_of=now):
            continue
        yield fact, text


def _outcome(text, role):
    value = re.sub(r"\s+", " ", text).strip()[:160]
    if re.search("失败|超时|阻塞|无法完成|没成功", text):
        return "失败与阻碍", value
    if role == "assistant":
        if re.search("预算|报价|费用", text[:160]) and len(MONEY.findall(text)) >= 2:
            total = re.search(r"(?:合计|总计|总额|合共)[约为：:\s]*([0-9, .]+)\s*元", text)
            amount = "，合计 " + total[1].strip() + " 元" if total else ""
            return "已有产出", "已整理分项费用估算" + amount
        if re.search(r"草稿|初稿|邀请函", text[:80]):
            return "草稿（未发送）", value
        return None
    if re.search("草稿|初稿|未发送|没发出", text):
        return "草稿（未发送）", value
    if re.search("等待|等对方|等回复|待回复", text):
        return "等待他人", value
    if re.search("待办|待处理|还没|尚未|未完成|还需|下一步|我计划|我要", text):
        return "待办", value
    if re.search(r"已(?:经)?(?:完成|提交|交付|发给|通过|验收|上线|发布|部署)|完成了|提交了|已发出|交付了", text):
        return "已完成", value
    return None


def _yuan(value):
    return str(int(value)) if value == int(value) else format(value, ".2f")


def _comparison(db, account, start, now, ledger):
    """A local comparison needs an explicit live grant and two eligible user facts."""
    budget = quote = None
    for fact in memory.iter_current(db, account, now):
        text = fact["text"]
        if (fact["role"] != "user" or fact["expires"] or NOISE.search(text)
                or not re.search("换机|电脑|笔记本", text) or instant(fact["at"]) > now
                or memory.forbidden(db, account, fact["cid"], fact["source_id"], text, as_of=now)):
            continue
        figure = memory_facets.computer_price(text)
        if not figure:
            continue
        kind, amount = figure
        # Check the presence and provenance of both original messages. The
        # eligible, possibly corrected text was validated above. Revalidating
        # the old text would suppress every correction as a stale source.
        if ledger and not db.execute("""SELECT 1 FROM records
                WHERE account=? AND id=? AND conversation_id=? AND role='user'
                AND kind IN ('message','history')""", (account, fact["source_id"], fact["cid"])).fetchone():
            return None
        if kind == "budget" and not budget:
            budget = (amount, fact["source_id"])
        elif kind == "quote" and not quote and instant(fact["at"]) >= start:
            quote = (amount, fact["source_id"])
        if budget and quote:
            delta = budget[0] - quote[0]
            phrase = ("低于" if delta > 0 else "高于") + f"预算 {_yuan(abs(delta))} 元" if delta else "与预算相同"
            return f"按你提供的换机报价 {_yuan(quote[0])} 元计算，{phrase}。建议先核对内存规格和保修条件。", [budget[1], quote[1]]
    return None


def generate(db, account, period, now):
    now = instant(now)
    start = _start(period, now)
    sections = defaultdict(dict)
    used = set()
    ledger = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='records'").fetchone()

    def visible(source):
        if not ledger:
            return True
        record = db.execute("SELECT conversation_id, text FROM records WHERE account=? AND id=?",
                            (account, source)).fetchone()
        return record and not memory.forbidden(db, account, record[0], source, record[1], as_of=now)

    def add(section, text, sources):
        entry = sections[section].setdefault(text, [])
        entry.extend(source for source in sources if source and source not in entry)

    rows = items.listing(db, account, now)
    featured = set()
    if period in ("day", "evening"):
        morning = period == "day"
        lower, upper = (now, start + timedelta(days=1)) if morning else (
            start + timedelta(days=1), start + timedelta(days=2))
        for _, _, title, times, item in agenda.combined(db, account, rows, lower, upper, now):
            refs = item.get("sources") or [item["source_id"]]
            if NOISE.search(title) or not all(map(visible, refs)):
                continue
            add("今天接下来" if morning else "明天的安排", times + " · " + title, refs)
            featured.add(item["id"])
            if len(featured) == 5:
                break

    for item in rows:
        refs = item.get("sources") or [item["source_id"]]
        used.update(refs)
        if instant(item["created_at"]) > now or item["status"] in {"stopped", "expired", "rejected", "cancelled"}:
            continue
        if NOISE.search(item["title"]) or not sanitize(item["title"]) or not all(map(visible, refs)):
            continue
        if item["kind"] == "comparison":
            if item["status"] == "active":
                comparison = _comparison(db, account, start, now, ledger)
                if comparison:
                    add("可选下一步", comparison[0], refs + comparison[1])
            continue
        # Catch-up bookkeeping is not work done in the new report period.
        changed = next((h["at"] for h in reversed(item["history"])
                        if h["reason"] != "已过有效提醒窗口"), item["created_at"])
        dates = [changed, item["due_at"], item["remind_at"]]
        if not any(d and start <= instant(d) <= now for d in dates):
            continue
        title = item["title"]
        state = item["status"]
        if state == "completed":
            add("已完成", title + "（用户自述）", refs)
            continue
        if state == "paused":
            add("已暂停", title, refs)
            continue
        if item.get("attempts"):
            add("失败与阻碍", title + " · " + item["reason"], refs)
        if item.get("draft"):
            add("草稿（未发送）", title + " · " + item["gap"], refs)
        if item["id"] in featured:
            continue
        if item["due_at"]:
            title += " · 截止 " + instant(item["due_at"]).strftime("%Y-%m-%d %H:%M")
        elif item["remind_at"]:
            title += " · 提醒 " + instant(item["remind_at"]).strftime("%Y-%m-%d %H:%M")
        section = {"waiting": "等待他人", "pending": "待确认", "needs_time": "待补时间"}.get(state, "待办")
        add(section, title, refs)

    facts = [(f, text) for f, text in _facts(db, account, start, now) if f["source_id"] not in used]
    # iter_current breaks equal-time ties newest first. Order reports by the
    # user's statement time, independent of an earlier effective date.
    updates = sorted(reversed(facts), key=lambda pair: instant(pair[0]["at"]))
    for project, summary, section, refs in progress.consolidate(
            (f["source_id"], text) for f, text in updates if f["role"] == "user"):
        add(section, project + " · " + summary, refs)
        used.update(refs)
    for fact, text in facts:
        if fact["source_id"] in used:
            continue
        outcome = _outcome(text, fact["role"])
        if outcome:
            add(*outcome, [fact["source_id"]])

    sources, lines = [], [LABELS[period] + " · " + start.strftime("%Y-%m-%d") + " 至 " + now.strftime("%Y-%m-%d %H:%M")]
    priority = ["待确认", "待补时间", "失败与阻碍", "待办", "等待他人", "草稿（未发送）", "已完成", "已有产出", "可选下一步", "已暂停"]
    if period != "day":
        settled = ["已完成", "已有产出"]
        priority = settled + [name for name in priority if name not in settled]
    priority = ["今天接下来", "明天的安排"] + priority
    for section in priority:
        if sections.get(section):
            lines.append(section)
            for text, refs in sections[section].items():
                lines.append("• " + text)
                sources.extend(ref for ref in refs if ref not in sources)
    if not sources:
        lines.append("该时段暂无可核实的事项进展。")
    return {"text": "\n".join(lines), "sources": sources}
