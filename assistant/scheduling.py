"""Calendar interpretation uses the agreement's zone, never the viewer's zone."""
import calendar
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
WEEK = "一二三四五六日"
NUMBER = r"[零一二两三四五六七八九十\d]{1,3}"
CLOCK = re.compile(r"(凌晨|早上|早晨|上午|中午|下午|晚上|傍晚|今晚|明早|明晚)?\s*(" + NUMBER +
                   r")\s*(?:点|时|[:：](?=\s*\d))\s*(半|一刻|三刻|" + NUMBER + r")?(?:分)?")
_DATE_PART = r"(?:\d{1,2}|[零〇一二两三四五六七八九十]{1,3})"
DATE = re.compile(r"(?<![\d:：])(?:(\d{4}|[零〇一二三四五六七八九]{4}|[今明后])\s*[-年/]\s*)?"
                  rf"({_DATE_PART})\s*[-月/]\s*({_DATE_PART})(?:\s*[号日]|(?![\d:：]))")
_YEAR = {"今": 0, "明": 1, "后": 2}
WEEKDAY = re.compile(r"(下下|下|本|这|每)?(?:个)?(?:周(?:星期)?|星期|礼拜)([一二三四五六日天])(?!程)")
MONTH_DAY = re.compile(r"(下下|下|本|这)个?月\s*(" + NUMBER + r")\s*[号日]")
RELATIVE_DAY = re.compile(r"大后天|后天|明天|明早|明晚|明日|今天|今晚|今日")
_DAY_OFFSET = {"大后天": 3, "后天": 2, "明天": 1, "明早": 1, "明晚": 1, "明日": 1}
_WEEK_OFFSET = {"下下": 2, "下": 1}
UNSUPPORTED_DAY = re.compile(r"(?:下{3,}|上+)个?(?:周|星期|礼拜|月)|大{2,}后天|昨[天日晚]|前天|去年|前年|农历|阴历|大年[初三]")
NOTIFY = re.compile(r"提醒(?:我|一下|下|$|[，。 ！])|(?:帮我|请你)提醒|通知我|叫我|别让我忘(?:了|记)?")
_OFFSET = re.compile(r"(?:UTC|GMT)\s*[+-]\d{1,2}(?::\d{2})?", re.I)
_DURATION = re.compile(
    r"(?:(?P<days>" + NUMBER + r")天)?"
    r"(?:(?P<hours>" + NUMBER + r")个?半?(?:小时|钟头)|半个?(?:小时|钟头|钟))?"
    r"(?:(?P<minutes>" + NUMBER + r")(?:分钟|分(?!钟))|(?P<quarters>[一两二三123])刻钟?)?"
)
_RELATIVE = re.compile(r"(?<![\d.])(" + _DURATION.pattern + r")以?后(?=.{0,8}(?:提醒|叫我|通知我))")


def instant(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
    if not isinstance(dt, datetime) or dt.utcoffset() is None:
        raise ValueError("时间必须含时区")
    return dt.astimezone(SHANGHAI)


def iso(dt):
    return dt.isoformat() if dt else None


def number(raw):
    raw = raw.replace("〇", "零")
    if raw.isdigit():
        return int(raw)
    if "十" in raw:
        left, right = raw.split("十", 1)
        return (number(left) if left else 1) * 10 + (number(right) if right else 0)
    return int("".join(str("零一二三四五六七八九".index(c)) for c in raw.replace("两", "二")))


def zone_for(text, *, fallback=None):
    named = re.search(r"[A-Za-z]+/[A-Za-z_]+|纽约时间|东京时间|伦敦时间", text)
    if len(re.findall(r"[A-Za-z]+/[A-Za-z_]+|纽约时间|东京时间|伦敦时间|UTC|GMT", text, re.I)) > 1:
        raise ValueError("请指定一个时区")
    if named:
        name = {"纽约时间": "America/New_York", "东京时间": "Asia/Tokyo",
                "伦敦时间": "Europe/London"}.get(named[0], named[0])
        if name == "Asia/Shanghai":
            return SHANGHAI
        try:
            return ZoneInfo(name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("请补充 UTC 偏移量") from exc
    offset = re.search(r"(?:UTC|GMT)\s*([+-])(\d{1,2})(?::(\d{2}))?", text, re.I)
    if offset:
        minutes = int(offset[2]) * 60 + int(offset[3] or 0)
        if minutes > 840 or int(offset[3] or 0) > 59:
            raise ValueError("时区偏移量无效")
        return timezone(timedelta(minutes=minutes if offset[1] == "+" else -minutes))
    if re.search("UTC|GMT", text, re.I):
        return timezone.utc
    return fallback or SHANGHAI


def wall(day, hour, minute):
    local = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset():
        raise ValueError("该时刻有歧义，请明确 UTC 偏移量")
    return local


def weekday_date(match, now, anchor=None):
    """A bare weekday follows the named week in a range, otherwise use the next occurrence."""
    prefix = match[1]
    weekday = WEEK.index(match[2].replace("天", "日"))
    if anchor is not None and not prefix:
        return anchor + timedelta(days=(weekday - anchor.weekday()) % 7)
    delta = weekday - now.weekday() + 7 * _WEEK_OFFSET.get(prefix, 0)
    if delta < 0 and prefix not in ("本", "这"):
        delta += 7
    return now + timedelta(days=delta)


def day_of(text, now):
    """Resolve a single date. Never let a valid suffix silently authorize the wrong day."""
    if UNSUPPORTED_DAY.search(text):
        raise ValueError("请确认日期")
    days = []
    for match in DATE.finditer(text):
        month, day = number(match[2]), number(match[3])
        if match[1] in _YEAR:
            year = now.year + _YEAR[match[1]]
        elif match[1]:
            year = number(match[1])
        else:
            year = now.year + int((month, day) < (now.month, now.day))
        days.append(now.replace(year=year, month=month, day=day))
    for match in MONTH_DAY.finditer(text):
        month = add_months(now, _WEEK_OFFSET.get(match[1], 0))
        days.append(month.replace(day=number(match[2])))
    for match in RELATIVE_DAY.finditer(text):
        days.append(now + timedelta(days=_DAY_OFFSET.get(match[0], 0)))
    if len(days) > 1:
        raise ValueError("请确认具体日期")
    weekdays = list(WEEKDAY.finditer(text))
    if len(weekdays) > 1:
        if (not days and len(weekdays) == 2 and weekdays[0][1] in (None, "每")
                and "周一到周五" in text.replace("至", "到")):
            return now
        raise ValueError("请分别指定各个日期")
    if weekdays:
        match, = weekdays
        if days:
            if (days[0].weekday() != WEEK.index(match[2].replace("天", "日"))
                    or (match[1] and weekday_date(match, now).date() != days[0].date())):
                raise ValueError("日期与星期不一致，请确认")
        else:
            days.append(weekday_date(match, now))
    if days:
        return days[0]
    if cadence(text) in ("daily", "weekdays"):
        return now
    return None


def clocks(text):
    """Keep offsets so the date and the reminder verb can be bound to the right clock."""
    for pattern in (_OFFSET, DATE, MONTH_DAY, WEEKDAY):
        text = pattern.sub(lambda m: " " * len(m[0]), text)
    return list(CLOCK.finditer(text))


def clock_value(match, period=None):
    fraction = {"半": 30, "一刻": 15, "三刻": 45}
    hour = number(match[2])
    minute = fraction[match[3]] if match[3] in fraction else number(match[3] or "0")
    if match[1] in ("凌晨", "早上", "早晨", "明早", "上午") and hour > 12:
        raise ValueError("时段与时刻不一致")
    if match[1] in ("晚上", "今晚", "明晚") and hour in (0, 12):
        raise ValueError("请说明是当天还是次日零点")
    period = match[1] or period
    if period in ("下午", "晚上", "傍晚", "今晚", "明晚") and hour < 12:
        hour += 12
    if period == "中午" and 0 < hour < 6:
        hour += 12
    if period == "凌晨" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        raise ValueError("时刻无效")
    return hour, minute


def clock_of(text):
    found = clocks(text)
    return clock_value(found[0]) if found else None


def duration(raw):
    """Parse one complete duration. Never accept the valid prefix of a bad offset."""
    match = _DURATION.fullmatch(re.sub(r"\s", "", raw))
    if not match or not match[0]:
        raise ValueError("请明确时长")
    return (number(match["days"] or "0") * 1440 + number(match["hours"] or "0") * 60
            + 30 * ("半" in match[0]) + number(match["minutes"] or "0")
            + 15 * number(match["quarters"] or "0"))


def _pair(text, now, found, verb):
    first, second = found
    first_day = day_of(text[:first.end()], now)
    second_day = day_of(text[first.end():second.end()], now)
    if not (first_day or second_day):
        return None, None, None, None
    gap = text[first.end():second.start()].strip()
    if re.fullmatch(r"(?:到|至|[-~—])", gap):
        # An interval only names the event. No distinct alert time was specified.
        return None, None, first_day, None
    if re.search(r"或者|还是|[或和及、]", gap):
        raise ValueError("请确认提醒时间")
    if verb.start() < second.start(2):
        alert, event = first, second
        alert_day, event_day = first_day or second_day, second_day or first_day
    else:
        event, alert = first, second
        event_day, alert_day = first_day or second_day, second_day or first_day
    due = wall(event_day, *clock_value(event))
    # An unqualified second clock can inherit the first clock's period on the same day.
    inherited = event[1] if alert_day.date() == event_day.date() and alert is second else None
    when = wall(alert_day, *clock_value(alert, inherited))
    if when > due:
        raise ValueError("提醒在事项之后，请确认")
    rule = {"minutes": (due.date() - when.date()).days * 1440, "clock": (when.hour, when.minute)}
    return due, when, event_day, rule


def _lead(text, now, start):
    tail = re.split(r"提醒|叫我|通知我|[，。；！,;!]", text[start + 2:], maxsplit=1)[0]
    tail = re.sub(r"\s", "", tail)
    matches = clocks(tail)
    if matches:
        if len(matches) != 1 or matches[0].end() != len(tail):
            raise ValueError("请确认提前时间")
        exact = clock_value(matches[0])
        raw = tail[:matches[0].start()]
        if not raw.endswith("天"):
            raise ValueError("请确认提前哪天")
    else:
        exact, raw = None, tail
    minutes = duration(raw)
    if not minutes:
        raise ValueError("请确认提前时长")
    main = text[:start]
    day = day_of(main, now)
    clock = clock_of(main)
    if day and not clock and exact:
        return None, wall(day - timedelta(days=minutes // 1440), *exact), day, {"minutes": minutes, "clock": exact}
    due = wall(day, *clock) if day and clock else None
    rule = {"minutes": minutes, "clock": exact}
    return due, shifted(due, rule) if due else None, day, rule


def _countdown(text):
    compact = re.sub(r"\s", "", text)
    offsets = [match[1] for match in _RELATIVE.finditer(compact) if match[1]]
    if not offsets:
        # “过十分钟提醒我” and “十分钟后提醒我” describe the same delay.
        bare = re.search(r"过(" + _DURATION.pattern + r")(?=提醒|叫我|通知我)", compact)
        if bare and bare[1]:
            offsets.append(bare[1])
    if len(offsets) > 1 or (offsets and re.search(r"或(?:者)?|还是|任选", compact.split("提醒")[0])):
        raise ValueError("请指定一个倒计时")
    return duration(offsets[0]) if offsets else None


def _alarm_clause(text, verb, found):
    """Keep dates qualifying the alarm. Dates in the task object are not alternative alarms."""
    if verb and len(found) == 1 and found[0].end() <= verb.start():
        task = text[verb.end():].lstrip(" ，,")
        if (re.match(r"(?:请|帮我|去)?(?:查|看|下载|整理|准备|核对|总结|打印|提交|发送|带|提前)", task)
                and not re.search(r"通知我|提醒|叫我|或者|改[成到为]|推迟|提前\s*[零一二两三四五六七八九十半\d]", task)
                and (re.search(r"(?:天|周|月|星期|日)(?:要用|需要|要交|要发|要带)?的", task)
                     or re.match(r"提前(?:出发|到场|离开|签到|进场|准备)", task))):
            return text[:verb.start()]
    return text


def timing(text, now, *, fallback_zone=None):
    """Return due, trigger, original local day and relative lead rule."""
    now = now.astimezone(zone_for(text, fallback=fallback_zone))
    verb = NOTIFY.search(text)
    found = clocks(text)
    text = _alarm_clause(text, verb, found)
    lead = re.search(r"提前(?!到)|会前(?=\s*[零一二两三四五六七八九十半\d])", text)
    if lead:
        due, trigger, day, rule = _lead(text, now, lead.start())
    elif verb and len(found) > 1:
        if len(found) > 2:
            raise ValueError("请分别确认各个提醒时间")
        due, trigger, day, rule = _pair(text, now, found, verb)
    else:
        relative = _countdown(text) if verb else None
        if relative is not None:
            if found or not relative or day_of(text, now):
                raise ValueError("请确认使用时刻还是倒计时")
            delta = timedelta(minutes=relative)
            trigger = (now.astimezone(timezone.utc) + delta).astimezone(now.tzinfo)
            return None, trigger, trigger, None
        day = day_of(text, now)
        trigger = wall(day, *clock_value(found[0])) if day and found else None
        if not verb and "复盘" not in text:
            return trigger, None, day, None
        due, rule = None, None
    repeat = cadence(text)
    if trigger and repeat and (trigger <= now or (repeat == "weekdays" and trigger.weekday() >= 5)):
        if due and due > now:
            if trigger <= now:
                return due, None, day, rule
        moved = next_occurrence(trigger, now, str(now.tzinfo), repeat)
        day += timedelta(days=(moved.date() - trigger.date()).days)
        if due:
            due = wall(day, due.hour, due.minute)
        trigger = shifted(due, rule) if due and rule else moved
    return due, trigger, day, rule


def shifted(due, rule):
    delta = timedelta(minutes=rule["minutes"])
    if not rule["clock"] and rule["minutes"] % 1440:
        return (due.astimezone(timezone.utc) - delta).astimezone(due.tzinfo)
    target = wall(due - delta, *(rule["clock"] or (due.hour, due.minute)))
    if target > due:
        raise ValueError("提醒时间晚于截止时间")
    return target


def add_months(now, count):
    year, month = divmod(now.year * 12 + now.month - 1 + count, 12)
    return now.replace(year=year, month=month + 1, day=min(now.day, calendar.monthrange(year, month + 1)[1]))


def quiet(dt):
    return dt.hour >= 23 or dt.hour < 8


def cadence(text):
    if re.search(r"每(?:个)?工作日|周一(?:到|至)周五", text):
        return "weekdays"
    if re.search(r"每天|每日", text):
        return "daily"
    if re.search(r"每个?(?:周|星期|礼拜)", text):
        return "weekly"
    return None


def next_occurrence(previous, now, zone, repeat):
    local = previous.astimezone(zone_for(zone))
    days = (now.astimezone(local.tzinfo).date() - local.date()).days
    period = 1 if repeat in ("daily", "weekdays") else 7
    following = local + timedelta(days=max(0, days // period) * period)
    if following <= now:
        following += timedelta(days=period)
    if repeat == "weekdays" and following.weekday() >= 5:
        following += timedelta(days=7-following.weekday())
    return wall(following, following.hour, following.minute)


def next_week(previous, now, zone):
    return next_occurrence(previous, now, zone, "weekly")
