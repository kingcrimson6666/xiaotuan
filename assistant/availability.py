"""Account-local busy intervals. Never store meeting titles, participants or body text here."""
import re
from datetime import timedelta

from . import memory_facets, meetings
from .memory_rules import normalize
from .scheduling import (UNSUPPORTED_DAY, WEEKDAY, clock_value, clocks, day_of, duration, instant,
                         wall, weekday_date, zone_for)

_BUSY = re.compile(meetings.EVENT.pattern + r"|没空|抽不开身|不在|占用|出差|会面|约见|有约|培训|上课|看诊|就诊|航班")
_IGNORE = re.compile(r"不出差|不用|没会|没有会|不开会|有空|是否|可能|如果|假设|打算|准备开会|计划开会|别人|[他她]要|[?？]|吗")
_CANCEL = re.compile(r"取消|撤销|不去了|不用开会")
_MOVE = meetings.RESCHEDULE
_LENGTH = re.compile(r"(?:持续|时长|开|约为)\s*([\d一二两三四五六七八九十半个]+(?:小时|分钟|刻钟))")
_PERIOD = re.compile(r"上午|早上|下午|晚上|中午|全天")
_RANGES = {"上午": (8, 12), "早上": (6, 12), "下午": (12, 18), "晚上": (18, 24), "中午": (11, 14)}


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS pa_item_window(
        account TEXT,source TEXT,start REAL,stop REAL,PRIMARY KEY(account,source,start),
        CHECK (stop>start))""")
    db.execute("CREATE INDEX IF NOT EXISTS pa_item_window_stop ON pa_item_window(account,stop)")
    db.execute("""CREATE TABLE IF NOT EXISTS pa_window_origin(
        account TEXT,block TEXT,source TEXT,PRIMARY KEY(account,block,source))""")
    db.execute("CREATE INDEX IF NOT EXISTS pa_window_source ON pa_window_origin(account,source)")


def references(db, account, block):
    return list(dict.fromkeys([block] + [r[0] for r in db.execute(
        "SELECT source FROM pa_window_origin WHERE account=? AND block=?", (account, block))]))


def link(db, account, block, sources):
    db.executemany("INSERT OR IGNORE INTO pa_window_origin VALUES(?,?,?)",
                   [(account, block, ref) for ref in sources if ref != block])


def forget(db, account, source):
    """Do not let an edited time survive revocation of either source."""
    blocks = {source} | {r[0] for r in db.execute(
        "SELECT block FROM pa_window_origin WHERE account=? AND source=?", (account, source))}
    keys = [(account, key) for key in blocks]
    changed = db.executemany("DELETE FROM pa_item_window WHERE account=? AND source=?", keys).rowcount
    db.executemany("DELETE FROM pa_window_origin WHERE account=? AND block=?", keys)
    return bool(changed)


def _day_range(text, now):
    if UNSUPPORTED_DAY.search(text):
        return []
    matches = list(WEEKDAY.finditer(text))
    if len(matches) < 2:
        day = day_of(text, now)
        return [day] if day else []
    if len(matches) == 2 and re.fullmatch(r"\s*(?:到|至|[-~—])\s*", text[matches[0].end():matches[1].start()]):
        first = weekday_date(matches[0], now)
        last = weekday_date(matches[1], now, first)
        return [first + timedelta(days=i) for i in range((last.date() - first.date()).days + 1)]
    return [weekday_date(m, now) for m in matches]


def _hour(day, hour):
    return wall(day + timedelta(days=hour // 24), hour % 24, 0)


def _interval(day, text, found):
    if not found or "全天" in text:
        period = _PERIOD.search(text)
        if not period and "出差" not in text:
            return None
        start, end = _RANGES.get(period[0] if period else "", (0, 24))
        return _hour(day, start), _hour(day, end)
    start = wall(day, *clock_value(found[0]))
    if len(found) == 1:
        period = _LENGTH.search(text)
        # A start without an explicit end holds a single advisory hour.
        minutes = duration(period[1]) if period else 60
        end = start + timedelta(minutes=minutes)
    elif len(found) == 2 and re.search(r"到|至|[-~—～]", text[found[0].end():found[1].start()]):
        end = wall(day, *clock_value(found[1], found[0][1]))
        if re.search(r"次日|第二天", text):
            end += timedelta(days=1)
    else:
        return None
    return (start, end) if start < end else None


def parse(text, now):
    """Return half-open intervals; dates and DST are resolved in the event's zone."""
    zone = zone_for(text)
    local = now.astimezone(zone)
    found = clocks(text)
    days = _day_range(text, local)
    if len(days) > 1 and found:
        return []
    return [(start.timestamp(), end.timestamp()) for day in days
            if (pair := _interval(day, text, found)) for start, end in (pair,)]


def explicit_interval(text, recorded, start, stop):
    """Check the stored block against an explicit range, never an advisory default."""
    text = _MOVE.split(text, maxsplit=1)[-1]
    text = re.split(r"提前|会前|会后|散会后|提醒|通知", text, maxsplit=1)[0]
    found = clocks(text)
    if len(found) != 2 and not (len(found) == 1 and _LENGTH.search(text)):
        return False
    try:
        return (start, stop) in parse(text, instant(recorded))
    except (ValueError, OverflowError):
        return False


def explicit_after_move(db, account, source, begin, finish):
    """An inherited end is reliable only if a linked statement actually supplied the length."""
    rows = db.execute("""SELECT r.text,r.created_at FROM records r WHERE r.account=? AND
        (r.id=? OR r.id IN (SELECT source FROM pa_window_origin WHERE account=? AND block=?))""",
                      (account, source, account, source))
    for text, recorded in rows:
        detail = _MOVE.split(text, maxsplit=1)[-1]
        if len(clocks(detail)) < 2 and not _LENGTH.search(detail):
            continue
        try:
            for start, end in parse(detail, instant(recorded)):
                if end - start == finish - begin and explicit_interval(detail, recorded, start, end):
                    return True
        except (ValueError, OverflowError):
            pass
    return False


def observe(db, account, source, text, now, protected=()):
    if not _BUSY.search(text) or _IGNORE.search(text):
        return False
    move = _MOVE.search(text)
    cancel = _CANCEL.search(text)
    if move and cancel:
        return False
    try:
        intervals = parse(text[:move.start()] if move else text, now)
        if not intervals:
            return False
        if cancel or move:
            # Even in one thread, the same hour can have two different appointments.
            if len(intervals) != 1 or "提醒" in text:
                return False
            rows = db.execute("""SELECT source FROM pa_item_window
                WHERE account=? AND start=? AND stop=?""", (account, *intervals[0])).fetchall()
            if len(rows) != 1 or rows[0][0] in protected:
                return False
            target = parse(text[move.end():], now) if move else []
            if move and len(target) != 1:
                return False
            old = rows[0][0]
            label = memory_facets.project(normalize(text))
            if label:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='records'").fetchone():
                    return False
                row = db.execute("SELECT text FROM records WHERE account=? AND id=?", (account, old)).fetchone()
                if not row or label != memory_facets.project(normalize(row[0])):
                    return False
            if target:
                link(db, account, source, references(db, account, old))
            db.execute("DELETE FROM pa_item_window WHERE account=? AND source=? AND start=?",
                       (account, old, intervals[0][0]))
            if not db.execute("SELECT 1 FROM pa_item_window WHERE account=? AND source=?", (account, old)).fetchone():
                db.execute("DELETE FROM pa_window_origin WHERE account=? AND block=?", (account, old))
            intervals = target
        db.executemany("INSERT OR IGNORE INTO pa_item_window VALUES(?,?,?,?)",
                       [(account, source, start, end) for start, end in intervals])
        return True
    except (ValueError, OverflowError):
        return False


def occupied(db, account, now):
    # Retain compatibility with pre-interval all-day records without replaying old chats.
    spans = [tuple(row) for row in db.execute(
        "SELECT start,stop FROM pa_item_window WHERE account=? AND stop>?", (account, now.timestamp()))]
    for row in db.execute("SELECT DISTINCT day FROM pa_item_busy WHERE account=? AND day>=?",
                          (account, now.date().isoformat())):
        start = instant(row[0] + "T00:00:00+08:00")
        spans.append((start.timestamp(), (start + timedelta(days=1)).timestamp()))
    return spans
