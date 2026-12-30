"""Explicit before/after reminders. An unknown meeting end is a question, not a default."""
import re
from datetime import timedelta, timezone

from .scheduling import NOTIFY, clock_value, clocks, day_of, duration, instant, iso, timing, wall, zone_for

_AFTER = re.compile(r"会后|散会后|会议结束(?:之)?后|结束(?:之)?后")
_MEETING = re.compile(r"会议|开会|有会|例会|评审会?|讨论会|沟通会|面试|答辩|线上会|周会")
_RESCHEDULE = re.compile(r"改到|改为|调整到|推迟到|挪到|延到|提前到|改成")


def _span(text, now, fallback=None):
    local = now.astimezone(zone_for(text, fallback=fallback))
    day = day_of(text, local)
    found = clocks(text)
    if not day or not found or len(found) > 2:
        return None, None
    start = wall(day, *clock_value(found[0]))
    end = None
    if len(found) == 2 and re.search("到|至|[-—~～]", text[found[0].end():found[1].start()]):
        end = wall(day, *clock_value(found[1], found[0][1]))
        if end <= start:
            raise ValueError("请确认会议起止时间")
    return start, end


def _later(end, minutes):
    if end is None:
        return None
    return (end.astimezone(timezone.utc) + timedelta(minutes=minutes)).astimezone(end.tzinfo)


def parse(text, now):
    after = _AFTER.search(text)
    if not after or not _MEETING.search(text) or not NOTIFY.search(text[after.end():]):
        return []
    before = text[:after.start()].strip("，。； ")
    rest = text[after.end():]
    verb = NOTIFY.search(rest)
    detail = rest[verb.end():].strip("，。； ") or "确认结论和后续行动"
    clauses = []
    start = end = None
    minutes = None
    try:
        start, end = _span(before, now)
        offset = rest[:verb.start()].strip("，。； ")
        minutes = duration(offset) if offset else 0
        if minutes > 1440 or "每周" in text:
            minutes = None
    except (ValueError, OverflowError):
        pass
    common = dict(start=iso(start), end=iso(end))
    if NOTIFY.search(before):
        try:
            _, first, _, lead = timing(before, now)
        except (ValueError, OverflowError):
            first = lead = None
        clauses.append(dict(title=before.split("，")[0], due_at=iso(start),
                            remind_at=iso(first) if minutes is not None and start and lead else None,
                            lead=lead, meeting=dict(common, phase="before")))
    post = _later(end, minutes) if end and minutes is not None else None
    clauses.append(dict(title=detail, remind_at=iso(post),
                        meeting=dict(common, phase="after", minutes=minutes)))
    return clauses


def block(db, account, source, text, now):
    """Reserve an expressly timed meeting, never an alert about a future meeting."""
    meeting = _MEETING.search(text)
    verb = NOTIFY.search(text)
    if not meeting or not verb or meeting.start() > verb.start() or "每" in text:
        return False
    try:
        before = text[:verb.start()].split("提前", 1)[0]
        begin, end = _span(before, now)
        if begin:
            end = end or (begin + timedelta(hours=1))
            return db.execute("INSERT OR IGNORE INTO pa_item_window VALUES(?,?,?,?)",
                              (account, source, begin.timestamp(), end.timestamp())).rowcount == 1
    except (ValueError, OverflowError):
        pass
    return False


def before(text, now, due):
    verb = NOTIFY.search(text)
    marker = _MEETING.search(text)
    if not verb or not marker or marker.start() > verb.start():
        return None
    try:
        start, end = _span(text[:verb.start()].split("提前", 1)[0], now)
        if start == due:
            return dict(phase="before", start=iso(start), end=iso(end))
    except (ValueError, OverflowError):
        pass
    return None


def is_edit(text):
    return bool((_RESCHEDULE.search(text) or "取消" in text) and _MEETING.search(text) and "提醒" not in text)


def update(text, now, rows, cid, named=""):
    """Bind an edit to the same original event, never all meetings in a calendar."""
    change = _RESCHEDULE.search(text)
    if not is_edit(text) or re.search("是否|[?？]|可能|不要|别取消|不取消|没取消", text):
        return None
    relevant = [r for r in rows if r.get("meeting") and
                (r["project"] == named if named else r["cid"] == cid)]
    if not relevant:
        return None
    original = text[:change.start()] if change else text
    try:
        start, _ = _span(original, now)
        if start:
            relevant = [r for r in relevant if r["meeting"]["start"] == iso(start)]
        elif not named and not re.fullmatch(r"(?:请|帮我)?(?:取消)?(?:这次|这场|这个|刚才的)(?:会议|会|评审会)[。！ ]?", original):
            return None
        if len({r["source_id"] for r in relevant}) != 1:
            return None
        if not change:
            return relevant, None
        group = relevant[0]["meeting"]
        start, end = _span(text[change.end():], now, zone_for(relevant[0]["timezone"]))
        if start and start > now:
            if not end and group["end"] and group["start"]:
                span = instant(group["end"]) - instant(group["start"])
                end = (start.astimezone(timezone.utc) + span).astimezone(start.tzinfo)
            return relevant, (start, end)
    except (ValueError, OverflowError):
        return None
    return None


def move(item, start, end):
    from .scheduling import shifted
    info = item["meeting"]
    info.update(start=iso(start), end=iso(end))
    if info["phase"] == "before":
        trigger = shifted(start, item["lead"]) if item["lead"] else None
        item["due_at"] = iso(start)
    else:
        trigger = _later(end, info["minutes"]) if info["minutes"] is not None else None
    item.update(remind_at=iso(trigger), timezone=str(start.tzinfo), day=iso(start))
