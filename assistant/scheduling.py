"""Calendar interpretation uses the agreement's zone, never the viewer's zone."""
import calendar
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
WEEK = "一二三四五六日"
NUMBER = r"[零一二两三四五六七八九十\d]{1,3}"
CLOCK = re.compile(r"(凌晨|早上|早晨|上午|中午|下午|晚上|傍晚|今晚|明晚)?\s*(" + NUMBER +
                   r")\s*(?:点|时|[:：])\s*(半|" + NUMBER + r")?(?:分)?")
DATE = re.compile(r"(?:(\d{4})[-年/])?(\d{1,2})[-月/](\d{1,2})[号日]?")
WEEKDAY = re.compile(r"(下|本|这|每)?(?:周|星期)([一二三四五六日天])")


def instant(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
    if not isinstance(dt, datetime) or dt.utcoffset() is None:
        raise ValueError("时间必须含时区")
    return dt.astimezone(SHANGHAI)


def iso(dt):
    return dt.isoformat() if dt else None


def number(raw):
    if raw.isdigit():
        return int(raw)
    if "十" in raw:
        left, right = raw.split("十", 1)
        return (number(left) if left else 1) * 10 + (number(right) if right else 0)
    return int("".join(str("零一二三四五六七八九".index(c)) for c in raw.replace("两", "二")))


def zone_for(text, *, fallback=None):
    named = re.search(r"[A-Za-z]+/[A-Za-z_]+|纽约时间|东京时间|伦敦时间", text)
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


def day_of(text, now):
    match = DATE.search(text)
    if match:
        day = now.replace(year=int(match[1] or now.year), month=int(match[2]), day=int(match[3]))
        if not match[1] and day.date() < now.date():
            day = day.replace(year=day.year + 1)
        return day
    for pattern, days in (("后天", 2), ("明天|明早|明晚|明日", 1), ("今天|今晚|今日", 0)):
        if re.search(pattern, text):
            return now + timedelta(days=days)
    match = WEEKDAY.search(text)
    if match:
        delta = WEEK.index(match[2].replace("天", "日")) - now.weekday()
        if match[1] == "下" or (delta < 0 and match[1] not in ("本", "这")):
            delta += 7
        return now + timedelta(days=delta)
    return None


def clock_of(text):
    text = WEEKDAY.sub(" ", text)
    match = CLOCK.search(re.sub(r"(?:UTC|GMT)[+-]\d{1,2}(?::\d{2})?", "", text))
    if not match:
        return None
    hour, minute = number(match[2]), 30 if match[3] == "半" else number(match[3] or "0")
    if match[1] in ("下午", "晚上", "傍晚", "今晚", "明晚") and hour < 12:
        hour += 12
    if match[1] == "凌晨" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        raise ValueError("时刻无效")
    return hour, minute


def timing(text, now, *, fallback_zone=None):
    """Return due, trigger, original local day and relative lead rule."""
    now = now.astimezone(zone_for(text, fallback=fallback_zone))
    relative = re.search(r"(" + NUMBER + r")\s*(分钟|小时)后", text)
    if relative and "提醒" in text and "提前" not in text:
        trigger = now + timedelta(minutes=number(relative[1]) * (60 if relative[2] == "小时" else 1))
        return None, trigger, trigger, None
    lead = re.search(r"提前\s*(" + NUMBER + r")\s*(天|小时|分钟)", text)
    main = text[:lead.start()] if lead else text
    day = day_of(main, now)
    clock = clock_of(main)
    when = wall(day, *clock) if day and clock else None
    if lead and day:
        count = number(lead[1])
        offset = count * {"天": 1440, "小时": 60, "分钟": 1}[lead[2]]
        exact = clock_of(text[lead.end():])
        rule = {"minutes": offset, "clock": exact}
        return when, shifted(when or day, rule) if when or exact else None, day, rule
    if "提醒" in text or "复盘" in text:
        if when and "每周" in text and when <= now:
            when += timedelta(days=7)
        return None, when, day, None
    return when, None, day, None


def shifted(due, rule):
    target = due - timedelta(minutes=rule["minutes"])
    return wall(target, *rule["clock"]) if rule["clock"] else target


def add_months(now, count):
    year, month = divmod(now.year * 12 + now.month - 1 + count, 12)
    return now.replace(year=year, month=month + 1, day=min(now.day, calendar.monthrange(year, month + 1)[1]))


def quiet(dt):
    return dt.hour >= 23 or dt.hour < 8


def next_week(previous, now, zone):
    local = previous.astimezone(zone_for(zone))
    days = (now.astimezone(local.tzinfo).date() - local.date()).days
    following = local + timedelta(weeks=max(0, days // 7))
    if following <= now:
        following += timedelta(weeks=1)
    return wall(following, following.hour, following.minute)
