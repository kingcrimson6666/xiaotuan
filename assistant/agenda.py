"""Shared read-only view of work coming up in a report or a direct planning question."""
from datetime import datetime, timedelta
import re

from . import availability, meetings, memory, memory_facets
from .memory_rules import normalize, sanitize, sensitive
from .scheduling import day_of, instant

# Match the whole day before its week prefix. In “下周日程”, 日 starts 日程.
_PREFIX = r"(?:(?:这|下)个?|本)"
_WEEK = rf"{_PREFIX}(?:周|星期)"
_WEEKDAY = r"(?:[一二三四五六天]|日(?!程))"
_WHEN = re.compile(rf"今天|今日|明天|明早|明日|后天|{_PREFIX}周星期{_WEEKDAY}|"
                   rf"{_WEEK}{_WEEKDAY}|"
                   rf"(?:周|星期){_WEEKDAY}|{_WEEK}|接下来")
_MEETING_QUERY = re.compile(r"开会|会议|有会")
_ASK = re.compile(r"做什么|做啥|干什么|有什么|有哪些|有啥|什么安排|哪几|有没有会|(?:有会(?:议)?|开会)吗|先(?:做|忙|处理)(?:什么|哪个|哪件|哪一|啥)|"
                  r"(?:梳理|看看|列出|列一下|查看|盘点|查一下|整理|告诉我|安排一下).{0,14}(?:待办|日程|安排|提醒|任务|计划)")
_WHAT = re.compile(r"安排|排期|日程|提醒|待办|任务|计划|事项|会议|开会|有会|要忙|要做|做什么|干什么|做啥|先忙|先处理|截止")
_NOT_PLAN = re.compile(r"假设|比如|示例|转述|写一段|解释|取消|暂停|改到|昨天|上周|回顾|已经|做了|过去|天气|什么是|"
                       r"帮我跟进|请跟进|答应|我承诺|提前.{1,14}(?:提醒|通知)我|提醒我(?:去|先|提交|带|交|处理|写)")
_PLAN_WORDS = re.compile(
    r"请问|请你|麻烦你|帮我|给我|告诉我|列出|列一下|梳理|看看|查看|盘点|查一下|整理|安排一下|提醒我|"
    r"接下来|接着|有哪些|有什么|有啥|哪几|什么|应该|需要|比较好|优先|等待|处理|安排|日程|排期|计划|"
    r"待办|任务|事情|事项|工作|提醒|开会|有没有会(?:议)?|有会(?:议)?|会议|截止|到期|去做|要做|做啥|干啥|"
    r"[请我还已先做要该需有的都得干忙事个件项场呢啊呀吗吧了下本这到，,。！？?!、\s]")


def requested(text):
    """Only an explicit question about one's agenda, not a request to create an alert."""
    if not isinstance(text, str) or len(text) > 160 or _NOT_PLAN.search(text):
        return False
    if not (_ASK.search(text) and _WHAT.search(text) and
            (_WHEN.search(text) or re.search(r"我的(?:日程|待办|提醒|任务)|我(?:还)?有(?:哪些|什么)(?:待办|安排|任务)", text))):
        return False
    subject = _WHEN.sub("", normalize(text))
    project = memory_facets.project(subject)
    if project:
        subject = subject.replace(project + "项目", "")
    # A named third party, external event or quoted question must not reveal a personal agenda.
    return not _PLAN_WORDS.sub("", subject)


def _range(query, now):
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    when = next((w for w in _WHEN.findall(query) if w != "接下来"), "")
    if re.fullmatch(_WEEK, when):
        next_monday = midnight + timedelta(days=7 - now.weekday())
        if when.startswith("下"):
            return next_monday, next_monday + timedelta(days=7)
        return now, next_monday
    day = day_of(when.replace("个", "").replace("周星期", "周"), now)
    if day:
        start = day.replace(hour=0, minute=0, second=0, microsecond=0)
        return max(now, start), start + timedelta(days=1)
    return now, now + timedelta(days=7)


def _ref_ok(db, account, source, now):
    row = db.execute("SELECT conversation_id,text FROM records WHERE account=? AND id=?",
                     (account, source)).fetchone()
    return bool(row and not sensitive(row[1])
                and not memory.forbidden(db, account, row[0], source, row[1], as_of=now))


def _meeting_title(label, text):
    # Use the event type alone. The old title may still contain the original date.
    kind = meetings.CONFERENCE.search(text)
    return label + (kind[0] if kind and kind[0] not in ("开会", "有会") else "会议")


def _busy(db, account, start, end, now, project, confirmed):
    """Include explicitly reported occupancy. A guessed end is never shown as a known time."""
    records = db.execute("""SELECT w.source,w.start,w.stop,r.text,r.created_at
        FROM pa_item_window w JOIN records r ON r.account=w.account AND r.id=w.source
        WHERE w.account=? AND w.stop>? AND w.start<? ORDER BY w.start LIMIT 32""", (account, start.timestamp(), end.timestamp()))
    for source, begin, finish, text, recorded in records:
        label = memory_facets.mentioned_project(normalize(text))
        if project and project != label:
            continue
        refs = availability.references(db, account, source)
        if not all(_ref_ok(db, account, ref, now) for ref in refs):
            continue
        at = datetime.fromtimestamp(begin, now.tzinfo)
        title = _meeting_title(label, text) if meetings.CONFERENCE.search(text) else "已告知的占用"
        stamp = at.strftime("%m-%d %H:%M") + " 开始"
        if at < start:
            # Meetings with an alert may inherit their stated duration on reschedule.
            # Unconfirmed one-hour holds are useful to the planner only.
            if ((source, begin, finish) not in confirmed
                    and not availability.explicit_interval(text, recorded, begin, finish)
                    and not (len(refs) > 1 and availability.explicit_after_move(db, account, source, begin, finish))):
                continue
            until = datetime.fromtimestamp(finish, now.tzinfo)
            end_format = "%H:%M" if until.date() == at.date() else "%m-%d %H:%M"
            state = "按计划进行中" if at <= now else "跨日安排"
            stamp = f"{at:%m-%d %H:%M}–{until.strftime(end_format)} {state}"
        yield at, False, title, stamp, {
            "id": "window:" + source, "source_id": source, "sources": refs}


def entries(rows, start, end, now, *, project=""):
    """Order by the first future action. A suggested work block has no alarm authority."""
    events = []
    for item in rows:
        if (item["status"] not in ("active", "waiting") or not item.get("scope")
                or not sanitize(item["title"]) or sensitive(item["title"])
                or instant(item["created_at"]) > now or instant(item["updated_at"]) > now):
            continue
        if project and project != normalize(item.get("project", "")):
            continue
        meeting = item.get("meeting")
        title = item["title"]
        if meeting and meeting["phase"] == "before":
            title = _meeting_title(item.get("project") or "", title)
        labels = []
        for field, label in (("remind_at", "提醒"), ("plan_start", "建议准备"),
                             ("due_at", "开会" if meeting else "截止")):
            if not item.get(field):
                continue
            at = instant(item[field])
            if not start <= at < end or (item["expires_at"] and at >= instant(item["expires_at"])):
                continue
            if field == "remind_at" and item["autonomous"] and item["remind_at"] == item["due_at"]:
                continue
            if field == "plan_start" and item["plan_start"] == item["remind_at"]:
                continue
            labels.append((at, label))
        if not labels:
            continue
        if item["due_at"] and instant(item["due_at"]) >= end:
            labels.append((instant(item["due_at"]), "开会" if meeting else "截止"))
        labels.sort()
        stamp = "，".join(at.strftime("%m-%d %H:%M") + " " + label for at, label in labels)
        if item["status"] == "waiting":
            title += "（待确认是否收到）"
        if item.get("blocker") and not item.get("material"):
            title += "（待补报价）"
        events.append((labels[0][0], not item.get("priority"), title[:80], stamp, item))
    events.sort(key=lambda row: row[:3])
    return events


def combined(db, account, rows, start, stop, now, project=""):
    events = entries(rows, start, stop, now, project=project)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='records'").fetchone():
        # A preparation offer or a post-meeting reminder does not represent the
        # appointment itself. Only deduplicate a start already shown on this agenda.
        represented = {item["source_id"] for *_, item in events
                       if (item.get("meeting") or {}).get("phase") == "before"}
        confirmed = set()
        for row in rows:
            meeting = row.get("meeting")
            if meeting and meeting.get("start") and meeting.get("end"):
                confirmed.add((row["source_id"], instant(meeting["start"]).timestamp(),
                               instant(meeting["end"]).timestamp()))
        events.extend(e for e in _busy(db, account, start, stop, now, project, confirmed)
                      if e[-1]["source_id"] not in represented)
    events.sort(key=lambda event: event[:3])
    return events


def upcoming(db, account, query, at):
    if not requested(query) or not sanitize(query) or sensitive(query):
        return None
    from .items import listing
    now = instant(at)
    try:
        start, stop = _range(query, now)
    except ValueError:
        return None
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='records'").fetchone():
        return None
    project = memory_facets.project(_WHEN.sub("", normalize(query)))
    result = []
    events = combined(db, account, listing(db, account, now), start, stop, now, project)
    for _, _, title, stamp, item in events:
        if _MEETING_QUERY.search(query):
            if (item.get("meeting") or {}).get("phase") == "after" or not meetings.CONFERENCE.search(title):
                continue
        sources = item.get("sources") or [item["source_id"]]
        if all(_ref_ok(db, account, source, now) for source in sources):
            result.append({"事项": title, "时间": stamp, "依据": sources[-1]})
            if len(result) >= 5:
                break
    return result
