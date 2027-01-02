"""Shared read-only view of work coming up in a report or a direct planning question."""
from datetime import datetime, timedelta
import re

from . import availability, meetings, memory, memory_facets
from .memory_rules import normalize, sanitize, sensitive
from .scheduling import (DATE, MONTH_DAY, NUMBER, RELATIVE_DAY, UNSUPPORTED_DAY, WEEKDAY, day_of, instant,
                         number, weekday_date)

# Keep "日程" intact in "下周日程". Use the same tokens for booking and reading.
_PREFIX = r"(?:(?:这|下下|下)个?|本)"
_WEEK = rf"{_PREFIX}(?:周|星期|礼拜)"
_WEEKEND = rf"(?:{_PREFIX})?周末"
_FORWARD = rf"(?:未来|接下来)({NUMBER})天"
_WHEN = re.compile("|".join((_FORWARD, _WEEKEND, DATE.pattern, MONTH_DAY.pattern, RELATIVE_DAY.pattern,
                             WEEKDAY.pattern, _WEEK)))
_PERIOD = re.compile(r"凌晨|早上|上午|中午|下午|傍晚|晚上")
_HOURS = {"凌晨": (0, 6), "早上": (6, 12), "上午": (6, 12), "中午": (11, 14),
          "下午": (12, 18), "傍晚": (17, 20), "晚上": (18, 24)}
_JOIN = re.compile(r"\s*(?:到|至|[-~～—]|和|与|及|、)\s*")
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
    r"[请我还已先做要该需有的都得干忙事个件项场呢啊呀吗吧了下本这到各，,。！？?!、\s]")


def _subject(query):
    """Only allow conjunctions between dates, never erase a person's name."""
    dates = list(_WHEN.finditer(query))
    if UNSUPPORTED_DAY.search(query) or len(dates) > 2 or len(_PERIOD.findall(query)) > 1:
        return None
    if len(dates) == 2:
        left, right = dates
        if not _JOIN.fullmatch(query[left.end():right.start()]):
            return None
        query = query[:left.start()] + query[right.end():]
    return _PERIOD.sub("", _WHEN.sub("", query))


def requested(text):
    """Only an explicit question about one's agenda, not a request to create an alert."""
    if not isinstance(text, str) or len(text) > 160 or _NOT_PLAN.search(text):
        return False
    if not (_ASK.search(text) and _WHAT.search(text) and
            (_WHEN.search(text) or "接下来" in text or
             re.search(r"我的(?:日程|待办|提醒|任务)|我(?:还)?有(?:哪些|什么)(?:待办|安排|任务)", text))):
        return False
    subject = _subject(normalize(text))
    if subject is None:
        return False
    project = memory_facets.project(subject)
    if project:
        subject = subject.replace(project + "项目", "")
    # A named third party, external event or quoted question must not reveal a personal agenda.
    return not _PLAN_WORDS.sub("", subject)


def _days(query, midnight):
    """Half-open local calendar spans. Explicit lists do not include intervening days."""
    dates = list(_WHEN.finditer(query))
    if not dates:
        return [(midnight, midnight + timedelta(days=7))]
    when = dates[0][0]
    if len(dates) == 2:
        second = dates[1][0]
        join = query[dates[0].end():dates[1].start()].strip()
        first = day_of(when, midnight)
        weekday = WEEKDAY.fullmatch(second)
        last = weekday_date(weekday, midnight, first) if weekday and first else day_of(second, midnight)
        if not first or not last:
            raise ValueError("请指定两个具体日期")
        if join in ("和", "与", "及", "、"):
            return [(day, day + timedelta(days=1)) for day in sorted({first, last})]
        if last < first or (last - first).days > 365:
            raise ValueError("请核对日期范围")
        return [(first, last + timedelta(days=1))]
    future = re.fullmatch(_FORWARD, when)
    if future:
        count = number(future[1])
        if not 1 <= count <= 366:
            raise ValueError("请核对天数")
        return [(midnight, midnight + timedelta(days=count))]
    weekend = re.fullmatch(_WEEKEND, when)
    if weekend or re.fullmatch(_WEEK, when):
        offset = 14 if when.startswith("下下") else 7 if when.startswith("下") else 0
        monday = midnight + timedelta(days=offset - midnight.weekday())
        return [(monday + timedelta(days=5 if weekend else 0), monday + timedelta(days=7))]
    day = day_of(when, midnight)
    if day is None:
        raise ValueError("请确认日期")
    return [(day, day + timedelta(days=1))]


def _ranges(query, now):
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    period = _PERIOD.search(query)
    hours = _HOURS[period[0]] if period else None
    if not hours and re.search("明早|明晚|今晚", query):
        hours = _HOURS["早上" if "明早" in query else "晚上"]
    for start, stop in _days(query, midnight):
        if hours:
            if (stop - start).days > 31:
                raise ValueError("请缩短分时查询范围")
            while start < stop:
                begin, end = (start + timedelta(hours=n) for n in hours)
                if end > now:
                    yield max(begin, now), end
                start += timedelta(days=1)
        elif stop > now:
            yield max(now, start), stop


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
        WHERE w.account=? AND w.stop>? AND w.start<? ORDER BY w.start,w.source""", (account, start.timestamp(), end.timestamp()))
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
    query = normalize(query)
    try:
        spans = list(_ranges(query, now))
    except (ValueError, OverflowError):
        return None
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='records'").fetchone():
        return None
    project = memory_facets.project(_subject(query))
    rows = listing(db, account, now)
    result = []
    for start, stop in spans:
        for _, _, title, stamp, item in combined(db, account, rows, start, stop, now, project):
            if _MEETING_QUERY.search(query):
                if (item.get("meeting") or {}).get("phase") == "after" or not meetings.CONFERENCE.search(title):
                    continue
            sources = item.get("sources") or [item["source_id"]]
            if all(_ref_ok(db, account, source, now) for source in sources):
                result.append({"事项": title, "时间": stamp, "依据": sources[-1]})
    return result
