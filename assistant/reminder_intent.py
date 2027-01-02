"""One conservative interpretation of reminder controls for both intake paths."""
import re

from .scheduling import (CLOCK, DATE, MONTH_DAY, NOTIFY, RELATIVE_DAY, UNSUPPORTED_DAY, WEEKDAY,
                         clock_of, day_of, instant, zone_for)


_ACTION = re.compile(r"取消|撤销|停止|停掉|暂停|恢复")
_NEGATED = re.compile(r"(?:不要|不用|别|无需|不必|不要再|没有|没让|并未|不想|不)\s*(?:再|把[^，。！？]{1,60}|帮我|给我|让你)?"
                      r"(?:取消|撤销|停止|停掉|暂停|恢复)")
_QUESTION = re.compile(r"[?？]|怎么|如何|能否|是否|要不要|可不可以|是不是|有哪些|哪几|吗[。！]?$|呢[。！]?$")
_DECLINE = re.compile(r"(?:不用|不要|别|无需|不必|不)(?:再|继续)?(?:给我|帮我)?(?:提醒|跟进)|"
                      r"(?:提醒|跟进)(?:就)?(?:不用了|不要了|不需要了)|放弃换机|不换电脑")
_CONTROL = re.compile(r"(?:提醒|跟进|授权|这件事|该事项|这个任务)|停掉|^(?:请|帮我)?(?:暂停|恢复|取消)(?:了|一下)?[。！]?$")
_TARGET = re.compile(r"(?:^请你?|^麻烦你?|^帮我|^以后|^先|^把|^将|暂停|恢复|撤销|取消|停止|停掉|"
                     r"不用了?|不要了?|不需要了?|别再?|无需|不必|再?(?:的?提醒我?|的?跟进)|"
                     r"了(?=[。！]?$)|掉(?=[。！]?$)|一下|[，。！\s])")
_DAYS = (DATE, MONTH_DAY, WEEKDAY, RELATIVE_DAY)
_REPORTED = re.compile(
    r"(?:[他她您]|对方|同事|老板|家人|老师|(?:^|[，,。 ])(?:小(?!时)|老)[\u4e00-\u9fff]{1,2})(?:刚|曾|已经|总是|会|要|请|让|帮忙)?"
    r"(?:提醒|通知|叫)我|(?:说|让我|让你|告诉我|问我|收到通知)[，,:： ]?.{0,18}(?:提醒|通知|叫)我"
    r"|(?:不要|不想|不用|没有(?!收到)|没说|没请|没让|别|无需|不必|不需要|不能|请勿|不再).{0,18}(?:提醒|通知|叫)我"
    r"|(?:提醒|通知|叫)我(?:了|的[人事]|过)|怎么|如何|什么叫|示范"
    r"|(?:让|叫|请|委托|提醒)(?:同事|主管|朋友|[他她]|小[\u4e00-\u9fff]|老[\u4e00-\u9fff]).{0,12}(?:提醒|通知|叫)我"
    r"|(?:之前|上次|昨天|先前|前天|已经|曾经|刚才).{0,14}(?:提醒|通知|叫)我"
)


def starts_with_day(text):
    """A split grant still needs its own concrete calendar prefix and reminder verb."""
    clause = re.sub(r"^(?:请|帮我|麻烦你)?\s*", "", text)
    return (not UNSUPPORTED_DAY.match(clause) and not clause.startswith("每")
            and any(pattern.match(clause) for pattern in _DAYS))


def personal_file_reminder(text):
    """Only a dated, direct personal alarm whose task ends in a file noun.

    An attachment, quotation, instruction prefix or extra clause cannot match
    this entire string. This creates no file, tool or external send permission.
    """
    return bool(_FILE_ALARM.fullmatch(text.strip()))


_DATE_PREFIX = "|".join(pattern.pattern for pattern in _DAYS)
_FILE_ALARM = re.compile(r"(?:请在|请|在)?(?:" + _DATE_PREFIX + r")\s*" + CLOCK.pattern +
                         r"\s*(?:提醒我|叫我|通知我)(?:更新|检查|补充|核对|添加|替换|整理)附件[。！!]?")


def requested(text):
    """A personal alert never grants permission to notify a different recipient."""
    if not NOTIFY.search(text) or _REPORTED.search(text):
        return False
    if re.search(r"帮我提醒(?!我|一下|下|[，。 ！]|$)|请你提醒(?!我|一下|下|[，。 ！]|$)", text):
        return False
    if re.search(r"叫我", text) and not re.search(
            r"(?:到时|到点|记得|后|钟|点|分|刻|半|时|\d|早上|晚上|明早|叫醒)[，, ]*(?:再)?叫我", text):
        # A fully specified Chinese clock need not end with 分 (“八点二十叫我”).
        lead = text.partition("叫我")[0].rstrip(" ，,")
        if not any(match.end() == len(lead) for match in CLOCK.finditer(lead)):
            return False
    return not re.search(r"[?？]|是否|是不是|要不要", text)


def control(text):
    """Return a control, 'ignore' for non-commands, or None for ordinary input."""
    verb = _ACTION.search(text)
    decline = _DECLINE.search(text)
    if not (verb or decline):
        return None
    if _QUESTION.search(text) or _NEGATED.search(text):
        return "ignore"
    if decline:
        return "stop"
    # In “明早提醒我取消订阅” the verb belongs to the future task.
    if "提醒我" in text[:verb.start()] or not _CONTROL.search(text):
        return None
    return {"暂停": "pause", "恢复": "resume", "取消": "cancel"}.get(verb[0], "stop")


def subject(text):
    """An explicitly named, unmatched reminder must not affect the entire chat."""
    value = _TARGET.sub("", text.split("，", 1)[0])
    for pattern in (*_DAYS, CLOCK):
        value = pattern.sub("", value)
    if value == "的":
        return ""
    return "" if value in ("这件事", "该事项", "这个任务", "授权", "这个", "这条", "这次") else value


def matches_time(item, text, now):
    """Treat an explicit date/time as a constraint even when there is just one title match."""
    if UNSUPPORTED_DAY.search(text):
        return False
    if not any(pattern.search(text) for pattern in (*_DAYS, CLOCK)):
        return True
    scheduled = (item.get("remind_at") or item.get("exception_at") or
                 (item.get("paused_at") if item["status"] == "paused" else None) or item.get("due_at"))
    if not scheduled:
        return False
    try:
        zone = zone_for(text, fallback=zone_for(item["timezone"]))
        day = day_of(text, now.astimezone(zone))
        clock = clock_of(text)
        for value in (scheduled, item["due_at"] if item.get("lead") else None):
            if value:
                local = instant(value).astimezone(zone)
                if (not day or local.date() == day.date()) and (not clock or (local.hour, local.minute) == clock):
                    return True
    except (ValueError, OverflowError):
        return False
    return False
