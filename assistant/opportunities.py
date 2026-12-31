"""Detect pending, evidence-backed offers. This module cannot authorize work or send messages."""
import re
from datetime import timedelta

from . import memory_facets
from .memory_rules import sensitive
from .scheduling import clock_of, day_of, instant, iso, wall, zone_for

_MEETING = re.compile(r"评审会?|例会|会议|开会|沟通会|复盘会|讨论会|面谈|面试|答辩|演示|汇报会")
_DEADLINE = re.compile(r"截止|交稿|交付|提交|上线|验收|发布|要交|要发")
_TRIP = re.compile(r"出差|出行|旅行|旅游")
_MISSING = re.compile(r"尚未|还没|没定|没准备|没齐|没到|没订|没买|没确认|未订|未定|未齐|未到|还缺|缺少|待确认|卡住|没有着落")
_RESOLVED = re.compile(r"已(?:经)?(?:收到|确认|解决|准备好|落实|定好|买好|订好|备齐|齐了|办妥|完成)|已到齐|都齐了|准备好了|备齐了|定好了|已齐全")
_DECLINE = re.compile(r"取消|撤销|不用|别再|不需要|不要|算了|作废|不去了")
_IGNORED = re.compile(r"[?？]|假设|可能|考虑|或许|也许|怎么|如何|哪天|听说|别人|说不定|万一|如果|还没准备好就|准备好了就|备齐了就|了吗")
_MATERIALS = {
    "议程": "议程|日程表|议题",
    "材料": "材料|资料|数据|文档|演示稿|幻灯片|附件|清单|文件",
    "报价": "报价|询价|成本明细",
    "地点": "会场|场地|地点|地址|会议室",
    "参会人": "参会人|与会者|参会名单",
    "行程": "机票|车票|火车票|航班|交通|行程",
    "住宿": "酒店|住宿|宾馆|民宿",
}


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS pa_item_signal(
        account TEXT,subject TEXT,tag TEXT,source TEXT,at REAL,detail TEXT,due TEXT,
        PRIMARY KEY(account,subject,tag))""")
    db.execute("CREATE INDEX IF NOT EXISTS pa_item_signal_source ON pa_item_signal(account,source)")


def _subject(text):
    project = memory_facets.mentioned_project(text)
    if project:
        return "project:" + project
    cities = {k for k in memory_facets.facets(text) if k.startswith("city:")}
    return next(iter(cities)) if len(cities) == 1 else None


def _event(text, subject, now):
    kind = _TRIP.search(text) if subject.startswith("city:") else _MEETING.search(text) or _DEADLINE.search(text)
    if not kind:
        return None
    try:
        day = day_of(text, now.astimezone(zone_for(text)))
        clock = clock_of(text)
        if not day:
            return None
        # The end of a day is a proposal expiry, never a guessed notification time.
        stop = wall(day, *clock) if clock else wall(day + timedelta(days=1), 0, 0)
        if stop <= now or stop > now + timedelta(days=45):
            return None
        return kind[0], iso(stop), bool(clock)
    except (OverflowError, ValueError):
        return None


def observe(db, account, source, text, now, rows, rules):
    """Return a change request only; signal storage and proposal creation share one transaction."""
    if sensitive(text) or _IGNORED.search(text) or text.count("项目") > 1:
        return None
    subject = _subject(text)
    if not subject:
        return None
    label = subject.split(":", 1)[1]
    domain = "life" if subject.startswith("city:") else "work"
    topic = "prepare:" + subject
    related = [row for row in rows if row.get("topic") == topic]
    material = next((k for k, v in _MATERIALS.items() if re.search(v, text)), None)
    if _DECLINE.search(text) or (material and _RESOLVED.search(text) and not _MISSING.search(text)):
        if material and not _DECLINE.search(text):
            db.execute("DELETE FROM pa_item_signal WHERE account=? AND subject=? AND tag='gap' AND detail=?",
                       (account, subject, material))
            related = [row for row in related if row.get("need") == material]
        else:
            db.execute("DELETE FROM pa_item_signal WHERE account=? AND subject=?", (account, subject))
        return {"close": related} if related else None
    if rules.get(domain + "_mode", rules["mode"]) == "quiet":
        return None
    event = _event(text, subject, now)
    gap = material if _MISSING.search(text) else None
    if not (event or gap):
        return None
    if domain == "work" and gap in ("行程", "住宿") or domain == "life" and gap not in (None, "行程", "住宿", "材料"):
        return None
    db.execute("DELETE FROM pa_item_signal WHERE account=? AND at<=?",
               (account, (now - timedelta(days=14)).timestamp()))
    for tag, detail, due in (("event", event[0] if event else None, event[1] if event else None),
                             ("gap", gap, None)):
        if detail:
            db.execute("""INSERT INTO pa_item_signal VALUES(?,?,?,?,?,?,?) ON CONFLICT(account,subject,tag)
                DO UPDATE SET source=excluded.source,at=excluded.at,detail=excluded.detail,due=excluded.due
                WHERE excluded.at>=pa_item_signal.at""", (account, subject, tag, source, now.timestamp(), detail, due))
    signals = {tag: (ref, detail, due) for tag, ref, detail, due in db.execute(
        "SELECT tag,source,detail,due FROM pa_item_signal WHERE account=? AND subject=? AND at<=?",
        (account, subject, now.timestamp()))}
    if set(signals) != {"event", "gap"} or len({s[0] for s in signals.values()}) < 2:
        return None
    when_id, what, date = signals["event"]
    missing_id, need, _ = signals["gap"]
    if related or instant(date) <= now or any(
            r["project"] == label and ("follow" in r["scope"] or "draft" in r["scope"]) for r in rows):
        return None
    return dict(topic=topic, kind="proposal", domain=domain, project=label, need=need,
                title=f"{label}{what} · 准备清单", gap=f"{need}尚待确认",
                expires_at=iso(min(now + timedelta(days=14), instant(date))),
                sources=[when_id, missing_id])


def checklist(item):
    if item["domain"] == "life":
        actions = ["出发前核对交通、住宿与到达时间", "确认取消或变更条件，保留必要凭据"]
    else:
        actions = ["会前核对目标、参与人及已确认的数据", "会后记录结论、待办、负责人和期限"]
    return [f"优先核对{item['need']}，目前没有已落实的记录。", *actions]


def suppressed(history, proposal, now):
    """Learn only from explicit rejections. Scope and expiry prevent permanent preference drift."""
    refusals = [row for row in history if row["status"] == "rejected"
                and row["kind"] == "proposal" and row["domain"] == proposal["domain"]
                and timedelta(0) <= now - instant(row["updated_at"]) < timedelta(days=14)]
    if any(row.get("topic") == proposal["topic"] for row in refusals):
        return True
    # Two distinct rejected offers buy a week of quiet for this type of suggestion.
    recent = {row["topic"] for row in refusals if row.get("topic", "").startswith("prepare:")
              and now - instant(row["updated_at"]) < timedelta(days=7)}
    return len(recent) >= 2
