"""Explicit before/after reminders. An unknown meeting end is a question, not a default."""
import re
from datetime import datetime, timedelta, timezone

from .scheduling import (DATE, MONTH_DAY, NOTIFY, RELATIVE_DAY, WEEKDAY, clock_value, clocks, day_of,
                         duration, instant, iso, timing, wall, zone_for)

_AFTER = re.compile(r"会后|散会后|会议结束(?:之)?后|结束(?:之)?后")
CONFERENCE = re.compile(r"客户会议|评审会|例会|沟通会|讨论会|复盘会|线上会|(?<![这上下本每])周会|汇报会|会议|开会|有会")
EVENT = re.compile(CONFERENCE.pattern + r"|面试|答辩")
_MEETING = re.compile(EVENT.pattern + r"|评审")
RESCHEDULE = re.compile(r"(?:改期|调整|推迟|挪|延|提前|延期|换|更改|改)(?:到|至)|改为|改成")
_DAY = re.compile("|".join((DATE.pattern, MONTH_DAY.pattern, RELATIVE_DAY.pattern)))
_PERIOD = re.compile(r"上午|下午|早上|早晨|晚上|中午|凌晨|傍晚")


def _span(text, now, fallback=None):
    local = now.astimezone(zone_for(text, fallback=fallback))
    day = day_of(text, local)
    found = clocks(text)
    if not day or not found or len(found) > 2:
        return None, None
    start = wall(day, *clock_value(found[0]))
    end = None
    if len(found) == 2:
        if not re.search("到|至|[-—~～]", text[found[0].end():found[1].start()]):
            return None, None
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


_NOT_ARRANGED = re.compile(
    r"我(?:的)?(?:老板|同事|领导|朋友)|(?:^|[，,。])(?:同事|朋友|主管|老板|领导|[他她](?!们?和我))|"
    r"同事的|听说|转告|[?？]|还没决定|要不要|会不会|可能|考虑|假设|如果|还未确认|还没确认|待确认|"
    r"还没确定|未确定|没定下来|没有会议|没有会|不开会|"
    r"上上?(?:个)?(?:周|星期|礼拜)|昨天|前天|上个月|(?:参加|出席|参与|开完)(?:了|过)|已经结束|已经开完|开过了")


def passive_report(text):
    """Keep historical and third-party reports out of the user's future calendar."""
    return not _MEETING.search(text) or not _NOT_ARRANGED.search(text)


def is_edit(text):
    return bool((RESCHEDULE.search(text) or "取消" in text or "撤销" in text) and _MEETING.search(text)
                and "提醒" not in text and not NOTIFY.search(text))


_UNCERTAIN_EDIT = re.compile(
    r"[?？]|是否|能否|要不要|可以吗|可以么|可能|要是|假设|如果|准备|计划|想要|考虑|听说|据说|建议|"
    r"别|不要|不必|不用|不取消|不改|没有|尚未|没取消|没改|我同事|同事的|通知我|叫我|每周|每月|每天|"
    r"会议室|纪要|材料|议程|文件|地点|报告|文档|报价|负责人|截止|提交|交付|或|还是|"
    r"申请|驳回|通知|消息|打算|不想|不会|不打算|先等|暂缓|取消不了|没法|并未|未取消|没能|"
    r"行不行|会不会|好不好|可不可以|是不是|能不能|能否|怎么样|怎么|如何|[吗呢][。！\s]*$")


def _conflicting_dates(text):
    """An edit must identify a single local day, not two alternatives or an overnight span."""
    # day_of() checks that an accompanying weekday agrees with the stated date.
    return (len(_DAY.findall(text)) > 1 or len(WEEKDAY.findall(text)) > 1
            or bool(re.search(r"次日|第二天|隔天|跨天", text)))


def _matches_period(original, when):
    # A period on its own is a constraint, never permission to edit another hour.
    markers = _PERIOD.findall(original)
    if not markers or clocks(original):
        return True
    ranges = {"凌晨": (0, 6), "早晨": (5, 10), "早上": (5, 12), "上午": (6, 12),
              "中午": (11, 14), "下午": (12, 18), "傍晚": (17, 20), "晚上": (18, 24)}
    low, high = ranges[markers[0]]
    return len(markers) == 1 and low <= when.hour < high


def project_label(text):
    """An explicit subject in a report. Do not use attendance questions as edit authority."""
    from .memory_facets import mentioned_project
    from .memory_rules import normalize
    return mentioned_project(normalize(text)) if "项目" in text else ""


def project_event(text):
    return bool(EVENT.search(text))


def is_named_edit(text):
    return "项目" in text and project_event(text) and is_edit(text)


def named_edit(db, account, text, now):
    """Resolve one dated reservation across chats, with or without an associated alarm."""
    from .memory_facets import project
    from .memory_rules import normalize
    if not passive_report(text) or _UNCERTAIN_EDIT.search(text) or text.count("项目") != 1:
        return None
    label = project(normalize(text))
    change = RESCHEDULE.search(text)
    if not label or len(RESCHEDULE.findall(text)) + text.count("取消") + text.count("撤销") != 1:
        return None
    original = text[:change.start()] if change else text
    if _conflicting_dates(original) or (change and _conflicting_dates(text[change.end():])):
        return None
    kind = EVENT.search(original)
    if not kind or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='records'").fetchone():
        return None
    try:
        zone = zone_for(original)
        day = day_of(original, now.astimezone(zone))
        begin, finish = _span(original, now)
        if clocks(original) and not begin:
            return None
        # An edit cannot pick the newest entry when two reservations match.
        rows = db.execute("""SELECT w.source,w.start,w.stop,r.text,r.created_at
            FROM pa_item_window w JOIN records r ON w.account=r.account AND w.source=r.id
            WHERE w.account=? AND r.role='user' AND w.start>? ORDER BY w.start LIMIT 129""",
                          (account, now.timestamp())).fetchall()
        if len(rows) > 128:
            return None
        found = []
        for ref, at, stop, report, recorded in rows:
            if instant(recorded) > now or project_label(report) != label or not EVENT.search(report):
                continue
            if kind[0] not in ("会议", "开会") and kind[0] not in report:
                continue
            if begin and begin.timestamp() != at or finish and finish.timestamp() != stop:
                continue
            local = datetime.fromtimestamp(at, zone)
            if (day and day.date() != local.date()) or not _matches_period(original, local):
                continue
            found.append((ref, at, stop, report))
        if len(found) != 1:
            return None
        ref, at, stop, report = found[0]
        if db.execute("SELECT count(*) FROM pa_item_window WHERE account=? AND source=?",
                      (account, ref)).fetchone()[0] != 1:
            return None
        if not change:
            return ref, None
        target = text[change.end():]
        start, end = _span(target, now, zone_for(report))
        if not start or start <= now:
            return None
        return ref, (start, end, stop - at)
    except (ValueError, OverflowError):
        return None


def update(text, now, rows, cid, named=""):
    """Bind an edit to the same original event, never all meetings in a calendar."""
    change = RESCHEDULE.search(text)
    if not is_edit(text) or _UNCERTAIN_EDIT.search(text) or not passive_report(text):
        return None
    relevant = [r for r in rows if r.get("meeting") and
                (r["project"] == named if named else r["cid"] == cid)]
    if not relevant:
        return None
    original = text[:change.start()] if change else text
    if _conflicting_dates(original) or (change and _conflicting_dates(text[change.end():])):
        return None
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
