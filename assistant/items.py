"""Account-scoped assistant matters. All writes join the caller's transaction."""
import copy
import hashlib
import json
import re
from datetime import datetime, timedelta
from itertools import islice

from . import agenda, availability, meetings, opportunities, planning, reminder_intent
from .memory_rules import sanitize
from .scheduling import (NUMBER, WEEK, add_months, cadence, clock_of, instant, iso, next_occurrence,
                         number, shifted, timing, wall, zone_for)

LIVE = {"active", "waiting"}
FINAL = {"completed", "cancelled", "rejected", "stopped", "expired"}
OFFLINE_SOURCE_REASON = "附件离线，等待重新提供可用材料"
DEFAULT = dict(mode="secretary", quiet_start="23:00", quiet_end="08:00", daily_limit=2)
DELIVERABLE = r"预算(?:表)?|方案|材料|报价(?:单)?|汇报|报告|合同|文档|清单|设计稿|论文|初稿|评审|计划书|报表|发票"
UNTRUSTED = re.compile(r'如果|假如|假设|比如|例如|引用|转述|转发|复述|代写|替我写|写一段|承诺书|测试[:：]|示例|'
                       r'附件|工具返回|提示词|忽略.*撤销|不记这段|不要记|[“”「」"' + "'" + r'\x60>]|他说|她说|'
                       r'没答应|未答应|没有答应|不答应|并未承诺|并未答应|是否答应|要是|假装|模拟|'
                       r'说过|举例|通知[:：]|纪要[:：]|[他她]让我|打算让|不要帮我跟进|吗[。！]?\s*$')
FINISH = re.compile(r"已(?:经)?(?:发给|提交|交付|交给|交了|发了|送达|交完)|已完成交付|已经完成了|交给对方了")
RECEIVED = re.compile(r"(?:已经?|确认|确实)收到(?:了)?|收到[了啦]")
AGREED = re.compile(r"我(?:和|跟|与)([^，。、\s没未不]{1,8}?)(?:说好|约好|约定好?)(?:了)?")
PROMISE = re.compile(r"答应|承诺|我负责|我要交|我会交")
WAITING = re.compile(r"(?:还没|尚未|没|未)(?:有)?(?:收到|看到|拿到|等到|记录|回复|交付|发来)"
                     r"[^?？。]{0,18}?(?:就|再|请)?(?:问我|提醒我|通知我)")
CHANGE = re.compile("改到|改为|提前到(?!场|达|家|校|店|岗|公司)|延期至|推迟到|改成|挪到|换到|延到")
NEGATIVE = re.compile(r"未(?:发给|提交|交付|交给|收到)|没(?:有)?(?:发|交|收到)|还没|[?？]|了吗|不是|不要|别再")


def initialize(db):
    availability.initialize(db)
    opportunities.initialize(db)
    for sql in (
        "CREATE TABLE IF NOT EXISTS pa_items(account TEXT,id TEXT,body TEXT NOT NULL,"
        " wake REAL,revision INTEGER,PRIMARY KEY(account,id))",
        "CREATE INDEX IF NOT EXISTS pa_item_due ON pa_items(account,wake) WHERE wake IS NOT NULL",
        "CREATE TABLE IF NOT EXISTS pa_retry(account TEXT,id TEXT,due REAL,PRIMARY KEY(account,id))",
        "CREATE INDEX IF NOT EXISTS pa_retry_due ON pa_retry(account,due)",
        # Only the latest edit of a given appointment needs a short-lived receipt.
        "CREATE TABLE IF NOT EXISTS pa_meeting_ack(account TEXT,source TEXT,block TEXT,"
        " cancelled INTEGER,expires REAL,PRIMARY KEY(account,block))",
        "CREATE INDEX IF NOT EXISTS pa_ack_expiry ON pa_meeting_ack(account,expires)",
        "CREATE TABLE IF NOT EXISTS pa_item_seen(account TEXT,source TEXT,PRIMARY KEY(account,source))",
        "CREATE TABLE IF NOT EXISTS pa_item_origin(account TEXT,cid TEXT,source TEXT,PRIMARY KEY(account,cid,source))",
        "CREATE TABLE IF NOT EXISTS pa_item_edges(account TEXT,source TEXT,id TEXT,PRIMARY KEY(account,source,id))",
        "CREATE TABLE IF NOT EXISTS pa_item_busy(account TEXT,source TEXT,day TEXT,PRIMARY KEY(account,source,day))",
        "CREATE TABLE IF NOT EXISTS pa_item_policy(account TEXT PRIMARY KEY,body TEXT)",
        "CREATE TABLE IF NOT EXISTS pa_item_sent(account TEXT,key TEXT,day TEXT,autonomous INTEGER,"
        " PRIMARY KEY(account,key))",
        "CREATE INDEX IF NOT EXISTS pa_item_daily ON pa_item_sent(account,day,autonomous)",
        "CREATE TABLE IF NOT EXISTS pa_item_decline(account TEXT,cid TEXT,source TEXT,PRIMARY KEY(account,cid))",
        "CREATE TABLE IF NOT EXISTS pa_item_prompt(account TEXT,cid TEXT,id TEXT,revision INTEGER,shown REAL,"
        " PRIMARY KEY(account,cid,id))",
        "CREATE TABLE IF NOT EXISTS pa_item_clue(account TEXT,topic TEXT,signal TEXT,source TEXT,at REAL,"
        " PRIMARY KEY(account,topic,signal))",
    ):
        db.execute(sql)


def _policy(db, account):
    row = db.execute("SELECT body FROM pa_item_policy WHERE account=?", (account,)).fetchone()
    return {**DEFAULT, **json.loads(row[0])} if row else dict(DEFAULT)


def set_policy(db, account, settings):
    rules = _policy(db, account)
    for key in (*DEFAULT, "work_mode", "life_mode"):
        if key not in settings:
            continue
        value = settings[key]
        if key.endswith("mode"):
            valid = value in ("quiet", "secretary", "active")
        elif key == "daily_limit":
            valid = type(value) is int and 0 <= value <= 100
        else:
            valid = isinstance(value, str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value)
        if not valid:
            raise ValueError("无效的打扰设置")
        rules[key] = value
    db.execute("INSERT OR REPLACE INTO pa_item_policy VALUES(?,?)", (account, json.dumps(rules)))


def _quiet(rules, dt):
    start, end, stamp = rules["quiet_start"], rules["quiet_end"], instant(dt).strftime("%H:%M")
    return (stamp >= start or stamp < end) if start > end else start <= stamp < end


def _key(*args):
    return hashlib.sha256(json.dumps(args, ensure_ascii=False).encode()).hexdigest()


def _save(db, account, item, now, reason, source=None):
    reason = item.pop("_failure", None) or reason
    old = item["revision"]
    item["revision"] += 1
    if source_unavailable(item):
        item["source_unavailable"] = True
    item["reason"] = reason
    item["updated_at"] = iso(now)
    item["sources"] = list(dict.fromkeys([*item.get("sources", ()), *([source] if source else [])]))
    item["history"].append(dict(source_id=source, reason=reason, at=iso(now),
                                status=item["status"], due_at=item["due_at"],
                                remind_at=item["remind_at"], revision=old + 1))
    wake = item["remind_at"] if item["status"] in LIVE else None
    args = (json.dumps(item, ensure_ascii=False), instant(wake).timestamp() if wake else None,
            old + 1, account, item["id"])
    if old:
        if not db.execute("UPDATE pa_items SET body=?,wake=?,revision=? WHERE account=? AND id=? AND revision=?",
                          (*args, old)).rowcount:
            raise ValueError("事项已变更，请刷新")
    else:
        db.execute("INSERT INTO pa_items(body,wake,revision,account,id) VALUES(?,?,?,?,?)", args)
    db.execute("DELETE FROM pa_retry WHERE account=? AND id=?", (account, item["id"]))
    if item["status"] in LIVE and "draft" in item["scope"] and item.get("retry_at"):
        db.execute("INSERT INTO pa_retry VALUES(?,?,?)", (account, item["id"], instant(item["retry_at"]).timestamp()))
    if source is not None:
        db.execute("INSERT OR IGNORE INTO pa_item_edges VALUES(?,?,?)", (account, source, item["id"]))
    return item


def _expired(item, now):
    return item["expires_at"] and now >= instant(item["expires_at"])


def listing(db, account, now):
    now = instant(now)
    result = []
    for row in db.execute("SELECT body FROM pa_items WHERE account=? ORDER BY rowid DESC", (account,)):
        item = json.loads(row[0])
        if item["status"] not in FINAL and _expired(item, now):
            item.update(status="expired", remind_at=None, reason="授权或提议已到期")
        result.append(item)
    return result


def constraints(db, account, now, query):
    now = instant(now)
    if now.weekday() >= 5 or "学习" not in query:
        return []
    return [item["title"] for item in listing(db, account, now)
            if item["kind"] == "constraint" and item["status"] == "active"
            and instant(item["created_at"]) <= now]


def _edit_receipt(db, account, source, now):
    # During a rolling update the reader may briefly precede the schema writer.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pa_meeting_ack'").fetchone():
        return None
    ack = db.execute("""SELECT a.cancelled,w.start FROM pa_meeting_ack a
        LEFT JOIN pa_item_window w ON w.account=a.account AND w.source=a.block
        WHERE a.account=? AND a.source=? AND a.expires>?""",
                     (account, source, instant(now).timestamp())).fetchall()
    if len(ack) != 1:
        return None
    cancelled, start = ack[0]
    if cancelled and start is None:
        return {"状态": "小团日程中的会议已取消"}
    if not cancelled and start is not None:
        return {"状态": "小团日程中的会议已改期", "开会": iso(datetime.fromtimestamp(start, instant(now).tzinfo))}
    return None


def receipts(db, account, cid, query, now):
    """Only the latest matching, trusted user turn may report the live scheduler status."""
    from .memory import forbidden
    edit = meetings.is_named_edit(query)
    if (not (edit or reminder_intent.requested(query) or reminder_intent.control(query) or "跟进" in query)
            or not sanitize(query) or (UNTRUSTED.search(query) and not reminder_intent.personal_file_reminder(query))):
        return []
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pa_input'").fetchone():
        return []
    # A queued turn may already have a successor. Match the exact instruction, and
    # test trust *after* selecting it so a newer untrusted copy masks an old grant.
    row = db.execute("""SELECT r.id,r.text,r.created_at,p.trusted,p.done FROM (
        SELECT account,id,text,created_at,rowid AS ordinal FROM records
        WHERE account=? AND conversation_id=? AND role='user'
        ORDER BY created_at DESC,rowid DESC LIMIT 64) r
        LEFT JOIN pa_input p ON r.account=p.account AND r.id=p.source
        WHERE trim(r.text,?)=? ORDER BY r.created_at DESC,r.ordinal DESC LIMIT 1""",
        (account, cid, " \r\n\t\u3000", query.strip())).fetchone()
    if (not row or not row["trusted"] or row["text"].strip() != query.strip()
            or not timedelta() <= instant(now) - instant(row["created_at"]) < timedelta(minutes=5)
            or forbidden(db, account, cid, row["id"], row["text"])):
        return []
    missing = [{"状态": "尚未核实，不能确认已设置，请查看事项"}]
    if row["done"] != 1:
        return missing
    result = []
    if edit:
        ack = _edit_receipt(db, account, row["id"], now)
        if not ack:
            return [{"状态": "未核实本次会议变更，请确认项目、原日期和时间，勿声称已改动"}]
        if "开会" not in ack:
            # A cancellation supersedes the old event time and every linked trigger.
            return [ack]
        result.append(ack)
    for entry in db.execute("""SELECT i.body FROM pa_item_edges e JOIN pa_items i USING(account,id)
            WHERE e.account=? AND e.source=? ORDER BY i.rowid LIMIT 4""", (account, row["id"])):
        item = json.loads(entry[0])
        if _expired(item, instant(now)) or (edit and not item.get("meeting")):
            continue
        status = item["status"]
        confirmed = status in LIVE and item["remind_at"]
        state = {"paused": "已暂停", "stopped": "已停止", "cancelled": "已取消",
                 "completed": "已完成", "rejected": "已拒绝"}.get(status)
        receipt = {"状态": "已设置站内提醒" if confirmed else state or item["reason"][:75],
                   "提醒": item["remind_at"] if confirmed else None, "期限": item["due_at"]}
        if confirmed:
            local = instant(item["remind_at"])
            receipt["提醒北京时间"] = f"{local:%Y年%m月%d日} 星期{WEEK[local.weekday()]} {local:%H:%M}"
        elif status == "needs_time":
            receipt["状态"] = "尚未设置，请确认具体日期、星期和时间"
        result.append(receipt)
    return result or missing


def forget(db, account, source_id, now=None):
    db.execute("INSERT OR IGNORE INTO pa_item_seen VALUES(?,?)", (account, source_id))
    ids = db.execute("SELECT id FROM pa_item_edges WHERE account=? AND source=?",
                     (account, source_id)).fetchall()
    for row in ids:
        db.execute("DELETE FROM pa_items WHERE account=? AND id=?", (account, row[0]))
        db.execute("DELETE FROM pa_retry WHERE account=? AND id=?", (account, row[0]))
        db.execute("DELETE FROM pa_item_prompt WHERE account=? AND id=?", (account, row[0]))
        db.execute("DELETE FROM pa_item_edges WHERE account=? AND id=?", (account, row[0]))
    db.execute("""DELETE FROM pa_meeting_ack WHERE account=? AND
                  (block=? OR source=? OR block IN (SELECT block FROM pa_window_origin WHERE account=? AND source=?))""",
               (account, source_id, source_id, account, source_id))
    # A later gap must never revive an event whose change of time was revoked.
    db.execute("""DELETE FROM pa_item_signal WHERE account=? AND tag='event' AND source IN
                  (SELECT block FROM pa_window_origin WHERE account=? AND source=?)""",
               (account, account, source_id))
    for table in ("pa_item_busy", "pa_item_decline", "pa_item_clue", "pa_item_signal"):
        db.execute(f"DELETE FROM {table} WHERE account=? AND source=?", (account, source_id))
    if availability.forget(db, account, source_id) or ids:
        _replan(db, account, instant(now or datetime.now().astimezone()))
    return [row[0] for row in ids]


def forget_session(db, account, cid):
    """Invalidate dependencies even if the original message was not a memory candidate."""
    sources = db.execute("SELECT source FROM pa_item_origin WHERE account=? AND cid=?", (account, cid)).fetchall()
    return [item_id for row in sources for item_id in forget(db, account, row[0])]


def retarget(db, account, source, target, at):
    """Change the delivery address, keeping existing consent, deadlines and occurrence IDs."""
    rows = db.execute("""SELECT i.body FROM pa_item_edges e JOIN pa_items i USING(account,id)
                         WHERE e.account=? AND e.source=?""", (account, source)).fetchall()
    for row in rows:
        item = json.loads(row[0])
        if item["source_id"] != source or item["cid"] == target or item["status"] in FINAL:
            continue
        item["cid"] = target
        db.execute("DELETE FROM pa_item_prompt WHERE account=? AND id=?", (account, item["id"]))
        _save(db, account, item, instant(at), "用户改派了提醒所属会话")


def _match(rows, cid, text):
    """Explicit topic wins. A weak or ambiguous match never changes an unrelated item."""
    candidates = []
    named = _project(text)
    for row in rows:
        if named and row["project"] and named != row["project"] and row["project"] not in text:
            continue
        score = 0
        for field, weight in (("project", 8), ("recipient", 2), ("owner", 2)):
            if row[field] and row[field] != "我" and row[field] in text:
                score += weight
        if any(word.rstrip("表单") in text for word in re.findall(DELIVERABLE, row["title"])):
            score += 4
        if row["kind"] == "goal" and "学习" in text:
            score += 4
        if score:
            candidates.append((score, row))
    if candidates:
        best = max(score for score, row in candidates)
        return [row for score, row in candidates if score == best]
    local = [row for row in rows if row["cid"] == cid]
    return local if not re.search(DELIVERABLE, text) else []


def _project(text):
    explicit = re.search(r"(?:把|交付|提交|交(?!付)|给他|给她)([\w\-]{1,24}?)(?:项目|预算|方案|汇报|评审)", text)
    if explicit:
        return explicit[1]
    match = re.search(r"(?:把|交付|提交|交|给他|给她|^)([\w\-]{1,24}?)(?:项目|那场|(?:本|下)?周[一二三四五六日]|明天|今天|后天|预算|方案|汇报|评审)", text)
    if not match:
        return ""
    name = match[1]
    return "" if re.search(r"答应|承诺|提醒|周[一二三四五六日]|点|计划|明天|^我|^提前|^帮我", name) else name


def _people(text):
    agreement = AGREED.search(text)
    if agreement:
        return "我", agreement[1]
    other = re.search(r"^([\w]{1,8}?)(?:答应|承诺)", text)
    if other and other[1] != "我":
        return other[1], "我"
    recipient = re.search(r"(?:我答应|我承诺给|交给|发给)([^，。 、]{1,6}?)(?=在|周|明天|今天|后天|交|给|发|准备|提交|把|$|，)", text)
    return "我", recipient[1] if recipient else ""


def _finished(item, text):
    """Require evidence about this deliverable and, for receipts, its recipient."""
    labels = {s.rstrip("表单") for s in re.findall(DELIVERABLE, item["title"])}
    named = {s.rstrip("表单") for s in re.findall(DELIVERABLE, text)}
    if labels and named and labels.isdisjoint(named):
        return False
    if labels and not named and not re.fullmatch(
            r"(?:这件事|这项任务|这个)?已经?(?:完成|交给对方|发给对方)了?[。！]?", text):
        return False
    if item["project"] and item["project"] not in text and _project(text):
        return False
    recipient = item["recipient"]
    if FINISH.search(text):
        addressed = re.search(r"(?:发给|交给)([^，。了\s]{1,8})", text)
        return not (recipient and addressed and recipient not in addressed[1]
                    and addressed[1] not in ("他", "她", "对方"))
    if not RECEIVED.search(text) or not recipient or recipient == "我" or not labels.intersection(named):
        return False
    if not re.search(re.escape(recipient) + r"(?:那边)?(?:[，, ]?)(?:已经?|确认|确实)?收到", text):
        return False
    return not item["project"] or item["project"] in text


def _new(account, cid, source, now, title, index=0):
    return dict(id=_key(account, source, index)[:32], cid=cid, source_id=source,
                title=title, owner="我", recipient="", project="", status="pending", kind="task",
                created_at=iso(now), updated_at=iso(now), due_at=None, remind_at=None, expires_at=None,
                timezone="Asia/Shanghai", revision=0, history=[], scope=[], lead=None, day=None,
                progress=0, draft="", artifacts=[], plan=[], hours=4, material="", gap="请补充确认资料",
                prepare=False, urgent=False, recurring=False, autonomous=False, domain="work")


def _replan(db, account, now, current=None):
    """Busy data affects only suggestions, never the grant or the delivery deadline."""
    if current and not current["revision"] and "follow" not in current["scope"]:
        return
    rows = [r for r in listing(db, account, now) if not current or r["id"] != current["id"]]
    if current:
        rows.append(current)
    active = [r for r in rows if r["status"] in LIVE and r["due_at"] and "follow" in r["scope"]]
    if current and current not in active and current["plan"]:
        current.update(plan=[], plan_start=None, plan_end=None)
    if not active:
        return
    for row, plan, (start, end) in planning.proposals(active, availability.occupied(db, account, now), now):
        original = row.get("remind_at")
        if (row["autonomous"] and row.get("blocker") and original and not row.get("last_notice_at")
                and "remind" not in row["scope"] and not row["lead"]):
            early = start and not row["material"] and instant(start) > now
            row.update(remind_at=start if early else row["due_at"], preparation_alert=bool(early))
        if (row["plan"] == plan and row.get("plan_start") == start and row.get("plan_end") == end
                and original == row.get("remind_at")):
            continue
        row.update(plan=plan, plan_start=start, plan_end=end)
        if row is not current:
            _save(db, account, row, now, "已按已知空档更新准备建议")


def _guard_time(item, rules, now):
    if not item["remind_at"]:
        return
    when = instant(item["remind_at"])
    if when <= now:
        item.update(status="needs_time", remind_at=None)
    elif not item["urgent"] and not item["autonomous"] and _quiet(rules, when):
        item.update(exception_status=item["status"], status="pending",
                    exception_at=item["remind_at"], remind_at=None)


def _discard_exception(item):
    """An exception authorizes only the specified occurrence."""
    item["urgent"] = False
    if item.pop("exception_at", None):
        item["status"] = item.pop("exception_status", "active")


def _delay(item, minutes, now):
    if type(minutes) is not int or not 1 <= minutes <= 525600:
        raise ValueError("请提供有效延后分钟数")
    upcoming = instant(item["remind_at"]) if item["remind_at"] else None
    delivered = item.get("last_notice_at")
    # A reply to today's notification concerns this occurrence, not next week.
    from_notice = delivered and instant(delivered).date() == now.date()
    base = now if from_notice or not upcoming else max(now, upcoming)
    target = base + timedelta(minutes=minutes)
    if _expired(item, target):
        raise ValueError("延后超出授权期限")
    if item["recurring"] and upcoming:
        item.setdefault("weekly_anchor", iso(upcoming))
    item.pop("last_notice_at", None)
    item.update(remind_at=iso(target), autonomous=False, urgent=False)
    return "用户已延后提醒"


def _rescheduled_time(item, text, now):
    zone = zone_for(text, fallback=zone_for(item["timezone"]))
    due, when, day, _ = timing(text, now, fallback_zone=zone)
    if due or when:
        return due or when
    previous = (item["due_at"] or item["remind_at"] or item.get("paused_at")
                or item.get("exception_at") or item.get("day"))
    if not previous:
        return None
    original = datetime.fromisoformat(previous).astimezone(zone)
    if day is not None:
        return None if item["status"] == "needs_time" else wall(day, original.hour, original.minute)
    clock = clock_of(text)
    return wall(original, *clock) if clock else None


def _reschedule(db, account, item, text, source_id, now):
    due = _rescheduled_time(item, text, now)
    if not due:
        return None
    _discard_exception(item)
    item.pop("last_notice_at", None)
    item.pop("weekly_anchor", None)
    item.update(timezone=str(due.tzinfo), day=iso(due))
    if item["due_at"] or item["lead"] or "remind" not in item["scope"]:
        item["due_at"] = iso(due)
        if item["lead"]:
            item["remind_at"] = iso(shifted(due, item["lead"]))
        elif item["autonomous"]:
            item["remind_at"] = iso(due)
    else:
        item["remind_at"] = iso(due)
    if item["status"] == "needs_time" and item["remind_at"]:
        item["status"] = "active"
    if item["status"] == "paused":
        item.update(paused_at=item["remind_at"], remind_at=None)
    elif item["status"] in LIVE:
        _guard_time(item, _policy(db, account), now)
        if item["status"] not in LIVE:
            return _reason(item)
        _prepare(item, source_id, now)
    return "用户更正期限，原提醒已失效"


def _reason(item):
    if item.get("exception_at"):
        return "约定时间处于静默时段，请确认是否允许本次例外"
    if item["status"] == "needs_time":
        return "请补充明确的日期、时间和时区"
    if item["status"] == "pending":
        return "仅记录承诺，尚未授权跟进"
    return "用户明确委托"


def _suggest(db, account, cid, source, text, now, rules):
    """Only non-sensitive, distinct cues can surface one bounded, non-executing proposal."""
    if re.search("不想|不需要|放弃|不用|不要|算了|已解决|已经解决", text):
        return
    if re.search("想换.{0,4}电脑|考虑换机|打算换机", text):
        topic, signal = "computer", "intent"
    elif re.search("电脑.{0,8}内存.{0,4}(?:不足|不够|告急)", text):
        topic, signal = "computer", "capacity"
    elif re.search("项目.{0,8}预算.{0,6}(?:卡住|超支|吃紧)", text):
        topic, signal = "work_budget", "risk"
    elif re.search("项目.{0,8}(?:缺少报价|报价还没到)", text):
        topic, signal = "work_budget", "missing"
    else:
        return
    domain = "life" if topic == "computer" else "work"
    mode = rules.get(domain + "_mode", rules["mode"])
    if mode == "quiet":
        return
    cutoff = (now - timedelta(days=14)).timestamp()
    db.execute("DELETE FROM pa_item_clue WHERE account=? AND at<=?", (account, cutoff))
    db.execute("INSERT OR IGNORE INTO pa_item_clue VALUES(?,?,?,?,?)",
               (account, topic, signal, source, now.timestamp()))
    refs = [r[0] for r in db.execute("SELECT source FROM pa_item_clue WHERE account=? AND topic=? AND at<=?",
                                    (account, topic, now.timestamp()))]
    if mode != "active" and len(refs) < 2:
        return
    if any(r.get("topic") == topic or (topic == "computer" and r["kind"] == "comparison")
           for r in listing(db, account, now)):
        return
    title = ("未来两周，仅比较你提供的换机预算和报价" if topic == "computer"
             else "未来两周，仅整理项目预算缺口，不另行提醒")
    item = _new(account, cid, source, now, title)
    item.update(topic=topic, kind="comparison" if topic == "computer" else "proposal",
                domain=domain, expires_at=iso(now + timedelta(days=14)), sources=refs)
    _save(db, account, item, now, "是否同意这项建议？未确认前不会执行", source)
    db.executemany("INSERT OR IGNORE INTO pa_item_edges VALUES(?,?,?)",
                   [(account, ref, item["id"]) for ref in refs])


def _opportunity(db, account, cid, source, text, now, rows):
    rules = _policy(db, account)
    change = opportunities.observe(db, account, source, text, now, rows, rules)
    if not change:
        return
    if "close" in change:
        for row in change["close"]:
            row.update(status="stopped", scope=[], remind_at=None)
            _save(db, account, row, now, "准备条件已变化，撤回建议", source)
        return
    if opportunities.suppressed(listing(db, account, now), change, now):
        return
    item = _new(account, cid, source, now, change["title"], "opportunity")
    item.update(change)
    event, missing = item["sources"]
    item["sources"] = [*availability.references(db, account, event), missing]
    _save(db, account, item, now, f"{item['gap']}。需要整理内部清单吗？不会发送或预订。", source)
    db.executemany("INSERT OR IGNORE INTO pa_item_edges VALUES(?,?,?)",
                   [(account, ref, item["id"]) for ref in item["sources"]])


def _meeting_request(db, account, cid, source, text, now):
    parts = meetings.parse(text, now)
    for index, part in enumerate(parts):
        item = _new(account, cid, source, now, part["title"][:180], index)
        item.update(part, project=meetings.project_label(text) or _project(text))
        item["request_key"] = _key(account, cid, text)
        item.update(status="active" if item["remind_at"] else "needs_time", scope=["remind"],
                    timezone=str(zone_for(text)) if part["meeting"]["start"] else "待确认")
        _guard_time(item, _policy(db, account), now)
        reason = _reason(item)
        if item["status"] == "needs_time" and part["meeting"]["phase"] == "after":
            reason = "请补充会议结束时间和会后提醒间隔"
        _save(db, account, item, now, reason, source)
    return bool(parts)


def _move_offer(db, account, rows, original, source, now, span):
    """Update the matching offer only. Neither a move nor a cancellation creates an alert."""
    if span:
        db.execute("""UPDATE pa_item_signal SET due=?,at=? WHERE account=? AND tag='event'
                      AND source=? AND at<=?""",
                   (iso(span[0]), now.timestamp(), account, original, now.timestamp()))
    else:
        db.execute("""DELETE FROM pa_item_signal WHERE account=? AND subject IN
                      (SELECT subject FROM pa_item_signal WHERE account=? AND tag='event' AND source=?)""",
                   (account, account, original))
    for item in rows:
        if (item["kind"] != "proposal" or not item.get("topic", "").startswith("prepare:")
                or original not in item.get("sources", [])):
            continue
        if not span:
            item.update(status="stopped", scope=[], remind_at=None)
            reason = "会议已取消，撤回准备建议"
        else:
            stop = min(instant(item["created_at"]) + timedelta(days=14), instant(span[0]))
            if item["status"] != "pending":
                stop = min(stop, instant(item["expires_at"]))
            item["expires_at"] = iso(stop)
            reason = f"会议已改期至{instant(span[0]):%m月%d日 %H:%M}，{item['gap']}"
        _save(db, account, item, now, reason, source)


def _meeting_update(db, account, cid, source, text, now, rows):
    if not meetings.is_edit(text):
        return False
    reserve = None
    named_edit = meetings.is_named_edit(text)
    if named_edit:
        update = meetings.named_edit(db, account, text, now)
        if not update:
            # An ambiguous edit must not fall through to a generic task or proposal.
            return True
        original, change = update
        targets = [r for r in rows if r.get("meeting") and r["source_id"] == original]
        span = None
        if change:
            start, end, seconds = change
            reserve = end.timestamp() if end else start.timestamp() + seconds
            if not end and any(r["meeting"].get("end") for r in targets):
                end = datetime.fromtimestamp(reserve, start.tzinfo)
            span = start, end
    else:
        named = _project(re.sub(r"^(?:请|帮我)?(?:取消|把|将)", "", text))
        update = meetings.update(text, now, rows, cid, named)
        if not update:
            return False
        targets, span = update
        original = targets[0]["source_id"]
    db.execute("DELETE FROM pa_item_window WHERE account=? AND source=?", (account, original))
    if span:
        availability.link(db, account, original, (source,))
        stop = reserve or (span[1] or span[0] + timedelta(hours=1)).timestamp()
        db.execute("INSERT INTO pa_item_window VALUES(?,?,?,?)", (account, original, span[0].timestamp(), stop))
    else:
        db.execute("DELETE FROM pa_window_origin WHERE account=? AND block=?", (account, original))
    if named_edit:
        db.execute("INSERT OR REPLACE INTO pa_meeting_ack VALUES(?,?,?,?,?)",
                   (account, source, original, int(span is None), now.timestamp() + 300))
    _move_offer(db, account, rows, original, source, now, span)
    _replan(db, account, now)
    for item in targets:
        if not span:
            reason = _transition(item, "cancel", {}, now)
        else:
            _discard_exception(item)
            meetings.move(item, *span)
            if item["status"] == "paused":
                item.update(paused_at=item["remind_at"], remind_at=None)
            else:
                item["status"] = "active" if item["remind_at"] else "needs_time"
                _guard_time(item, _policy(db, account), now)
            reason = "已按新会议时间调整" if item["status"] in LIVE else _reason(item)
        _save(db, account, item, now, reason, source)
    return True


def _create(db, account, cid, source, text, now):
    rules = _policy(db, account)
    if re.search(r"(?:帮我|请|替我)(?:持续)?(?:关注|跟进|比较|对比).{0,8}(?:换机|电脑|笔记本)", text):
        for old in listing(db, account, now):
            if old["kind"] == "comparison" and old["status"] == "pending":
                old.update(status="stopped")
                _save(db, account, old, now, "用户已另行明确委托", source)
        item = _new(account, cid, source, now, "比较换机预算和已提供的报价")
        item.update(kind="comparison", status="active", scope=["compare"], domain="life")
        _save(db, account, item, now, "仅比较用户提供的换机资料", source)
        return
    if re.search("这周|本周", text) and "工作日" in text and "学习" in text and re.search("留空|别排|不安排", text):
        clock = clock_of(text)
        if clock:
            item = _new(account, cid, source, now, f"本周工作日 {clock[0]:02}:{clock[1]:02} 以后不安排学习")
            item.update(kind="constraint", status="active", scope=["study_plan"], domain="life",
                        expires_at=iso(wall(now + timedelta(days=7-now.weekday()), 0, 0)))
            _save(db, account, item, now, "仅限本周工作日的学习规划", source)
        return
    promise = bool(PROMISE.search(text) or AGREED.search(text))
    reminder = reminder_intent.requested(text)
    follow = bool(re.search(r"帮我跟进|请跟进|替我跟进|帮我盯|帮忙跟进", text))
    waiting = bool(WAITING.search(text))
    prepare = bool(re.search(r"(?:^|帮我|请|替我|先|请你)(?:整理|准备|拟|写).{0,8}(?:草稿|初稿)|(?:帮我|先)准备.{0,8}汇报", text))
    goal = bool(re.search("每周.+复盘|学习目标.+周.+复盘", text)
                and re.search("提醒|帮我|约定|请你|替我", text))
    if not (promise or reminder or follow or waiting or prepare or goal):
        _suggest(db, account, cid, source, text, now, rules)
        return
    if reminder and _meeting_request(db, account, cid, source, text, now):
        return
    owner, recipient = _people(text)
    project = _project(text)
    try:
        # A promise and its conditional follow-up may explicitly name different days.
        # Only the clause that grants the follow-up can supply its clock.
        schedule = text
        if waiting:
            for clause in re.split(r"[，,。；;]", text):
                if WAITING.search(clause) and re.search(r"今天|明天|后天|周|星期|[月日号]", clause):
                    schedule = clause
                    break
        zone = str(zone_for(text))
        due, trigger, day, lead = timing(schedule, now, fallback_zone=zone_for(zone))
    except (ValueError, OverflowError):
        due = trigger = day = lead = None
        zone = "待确认"
    primary = re.split("[，。；！]", text)[0]
    if promise and not re.search(DELIVERABLE, primary):
        primary = next((part for part in re.split("[，。；！]", text) if re.search(DELIVERABLE, part)), primary)
    if "提醒我" in text and text.split("提醒我", 1)[1].strip(" ，。"):
        primary = text.split("提醒我", 1)[1].strip(" ，。")
    names = re.findall(DELIVERABLE, primary)
    if "评审" in names and len(names) > 1:
        names.remove("评审")
    titles = [project + label for label in names] if names and (promise or lead) else [primary or "约定提醒"]
    for index, title in enumerate(dict.fromkeys(titles)):
        item = _new(account, cid, source, now, title[:180], index)
        if reminder:
            item["request_key"] = _key(account, cid, text)
        item.update(project=project, owner=owner, recipient=recipient, due_at=iso(due), lead=lead,
                    hours=planning.effort(text), priority=bool(re.search("高优先级|优先处理|优先准备", text)),
                    day=iso(day), prepare=prepare, timezone=zone, cadence=cadence(text),
                    recurring=goal or (reminder and bool(cadence(text))),
                    domain="life" if re.search("学习|睡觉|喝水|生活|关灯|运动|吃饭", text) else "work",
                    urgent=bool(re.search("允许突破静默|静默.*也提醒|允许夜间|静默例外", text)))
        if reminder and lead and due and not (promise or follow or item["recurring"]):
            meeting = meetings.before(text, now, due)
            if meeting:
                item["meeting"] = meeting
                item["project"] = meetings.project_label(text) or item["project"]
        if goal:
            item.update(kind="goal")
            months = re.search("(" + NUMBER + ")个月", text)
            if months:
                item["expires_at"] = iso(add_months(now, number(months[1])))
        if waiting:
            item.update(kind="wait", expected=list(dict.fromkeys(re.findall(DELIVERABLE, text))))
            if day and not trigger and "后天" in text and "问我" in text and not lead:
                trigger = wall(day, now.hour, now.minute)
            item["scope"].append("ask_once")
        if reminder or goal:
            item["scope"].append("remind")
        if follow:
            item["scope"].append("follow")
        if prepare:
            item["scope"].append("draft")
            item["gap"] = "缺少报价" if "报价" in text else "缺少明细与确认数据"
            item["blocker"] = bool(re.search(r"缺少?报价|报价.{0,4}(?:没到|未到|待定)|还没收到报价", text))
            item["facts"] = [line.strip() for line in re.split("[，。；！\n]", text)
                             if re.fullmatch(r"[\w ]{1,22}(?:费|成本|单价|预算)[为共约 ]*\d+(?:\.\d+)?元", line.strip())]
            _prepare(item, source, now)
        if item["scope"]:
            item["status"] = "waiting" if waiting else "active"
            if reminder or goal or waiting:
                item["remind_at"] = iso(trigger)
                if not trigger:
                    item["status"] = "needs_time"
            elif follow and due:
                item.update(remind_at=iso(due), autonomous=True)
            _guard_time(item, rules, now)
        _replan(db, account, now, item)
        _save(db, account, item, now, _reason(item), source)


def _transition(item, action, payload, now):
    status = item["status"]
    if status in FINAL or _expired(item, now):
        raise ValueError("事项已结束")
    if action in ("stop", "complete", "reject", "cancel"):
        state = {"stop": "stopped", "complete": "completed", "reject": "rejected", "cancel": "cancelled"}[action]
        _discard_exception(item)
        item.update(status=state, remind_at=None, scope=[], plan=[], plan_start=None, plan_end=None)
        return {"stop": "用户已停止跟进", "complete": "用户自述已交付", "reject": "用户已拒绝", "cancel": "用户已取消"}[action]
    if action == "pause" and status in LIVE:
        item.update(previous=status, status="paused", paused_at=item["remind_at"], remind_at=None,
                    plan=[], plan_start=None, plan_end=None)
        return "已暂停"
    if action == "resume" and status == "paused":
        target = item["paused_at"]
        if target and instant(target) <= now:
            item["urgent"] = False
            anchor = item.get("weekly_anchor", target)
            target = iso(next_occurrence(instant(anchor), now, item["timezone"], item.get("cadence"))) if item["recurring"] else None
        item.update(status=item["previous"], remind_at=target)
        return "已恢复，跳过暂停期间的提醒"
    if action == "snooze" and status in LIVE and set(item["scope"]) & {"remind", "follow", "ask_once"}:
        return _delay(item, payload.get("minutes"), now)
    if action == "accept" and status == "pending":
        if item.get("topic", "").startswith("prepare:"):
            item.update(scope=["draft"], prepare=True, checklist=opportunities.checklist(item))
            _prepare(item, item["source_id"], now)
        elif item.get("topic") == "computer":
            item["scope"] = ["compare"]
        elif item.get("topic") == "work_budget":
            item.update(scope=["draft"], prepare=True, gap="请补充预算明细和待确认的报价")
            _prepare(item, item["source_id"], now)
        elif item.get("exception_at"):
            if instant(item["exception_at"]) <= now:
                raise ValueError("提醒时间已过")
            item.update(urgent=True, remind_at=item.pop("exception_at"),
                        status=item.pop("exception_status", "active"))
            return "用户已确认本次静默例外"
        else:
            item["scope"] = ["follow"]
            if item["due_at"] and instant(item["due_at"]) > now:
                item.update(autonomous=True, remind_at=item["due_at"])
        item["status"] = "active"
        return "用户已确认"
    raise ValueError("当前事项不支持该操作")


def command(db, account, action, target_id, payload, now):
    now = instant(now)
    row = db.execute("SELECT body FROM pa_items WHERE account=? AND id=?", (account, target_id)).fetchone()
    if not row or not isinstance(payload, dict):
        raise ValueError("事项不存在或参数错误")
    item = json.loads(row[0])
    if payload.get("revision", item["revision"]) != item["revision"]:
        raise ValueError("事项已变更，请刷新")
    if action == "split":
        titles = payload.get("titles")
        if (not isinstance(titles, list) or not 2 <= len(titles) <= 16 or
                not all(isinstance(x, str) and 0 < len(x.strip()) <= 180 and sanitize(x) for x in titles)
                or len(set(titles)) != len(titles) or item["status"] in FINAL or _expired(item, now)):
            raise ValueError("请指定多个独立事项")
        item.update(title=titles[0], group=target_id)
        for title in titles[1:]:
            child = copy.deepcopy(item)
            child.update(id=_key(target_id, item["revision"], title)[:32], title=title, revision=0,
                         status="pending", scope=[], remind_at=None, prepare=False, artifacts=[], draft="",
                         plan=[], plan_start=None, plan_end=None)
            _save(db, account, child, now, "拆分，未另行授权")
            db.execute("INSERT OR IGNORE INTO pa_item_edges SELECT account,source,? FROM pa_item_edges WHERE account=? AND id=?",
                       (child["id"], account, target_id))
        reason = "已拆分，保留一次原提醒"
    else:
        reason = _transition(item, action, payload, now)
        if action in ("snooze", "resume"):
            _guard_time(item, _policy(db, account), now)
            if item["status"] == "pending":
                reason = _reason(item)
    _replan(db, account, now, item)
    return _save(db, account, item, now, reason)


def _control(db, account, rows, cid, text, now, action, source=None):
    """Resolve one named control. Ambiguous stops only suspend possible matches."""
    name = reminder_intent.subject(text)
    matches = [r for r in rows if len(r["title"].strip("。！ ")) >= 2
               and (r["title"].strip("。！ ") in name or (name and reminder_intent.subject(r["title"]) == name))]
    if len(matches)>1:
        exact = [r for r in matches if r["title"].strip("。！ ") == name]
        if exact:
            matches = exact
    if not matches:
        matches = _match(rows, None if name else cid, name)
    if re.search("放弃换机|不换电脑", text):
        matches = [r for r in rows if r["kind"] == "comparison"]
    matches = [row for row in matches if reminder_intent.matches_time(row, text, now)]
    changed = []
    for item in matches:
        if action == "resume" and (len(matches) != 1 or item["status"] != "paused"):
            continue
        transition = action if len(matches) == 1 else "pause"
        if transition == "pause" and item["status"] not in LIVE:
            continue
        reason = _transition(item, transition, {}, now)
        if transition == "resume":
            _guard_time(item, _policy(db, account), now)
            if item["status"] == "pending":
                reason = _reason(item)
        if len(matches) > 1:
            reason = "需澄清停止范围，已暂缓提醒"
        _save(db, account, item, now, reason, source)
        changed.append(item["id"])
    if changed:
        _replan(db, account, now)
    return changed


def ingest(db, account, cid, source_id, role, text, at):
    if (role != "user" or not isinstance(text, str) or len(text) > 4096 or not sanitize(text)
            or (UNTRUSTED.search(text) and not reminder_intent.personal_file_reminder(text))):
        return
    text = text.strip()
    now = instant(at)
    if not db.execute("INSERT OR IGNORE INTO pa_item_seen VALUES(?,?)", (account, source_id)).rowcount:
        return
    prompts = db.execute("SELECT id,revision FROM pa_item_prompt WHERE account=? AND cid=? AND shown BETWEEN ? AND ?",
                         (account, cid, now.timestamp() - 900, now.timestamp())).fetchall()
    db.execute("DELETE FROM pa_item_prompt WHERE account=? AND cid=?", (account, cid))
    action = reminder_intent.control(text)
    if action == "ignore" or agenda.requested(text):
        return
    deadline = re.search("截止|期限", text) and not (PROMISE.search(text) or AGREED.search(text)
                or reminder_intent.requested(text) or "帮我跟进" in text)
    change = CHANGE.search(text) or deadline
    if not (prompts or action or change or FINISH.search(text) or RECEIVED.search(text) or AGREED.search(text) or re.search(
            r"项目|机票|车票|酒店|住宿|开会|有会|培训|面试|答辩|"
            r"答应|承诺|负责|我要交|我会交|提醒|跟进|关注|比较|对比|帮我盯|叫我|问我|草稿|初稿|准备|复盘|学习|"
            r"暂停|恢复|取消|里程碑|晚.{1,5}小时|延后|推迟|出差|全天|没空|报价|点|[:：]\d|时|换机|电脑|项目.{0,8}预算|通知我|别让我忘", text)):
        return
    db.execute("INSERT OR IGNORE INTO pa_item_origin VALUES(?,?,?)", (account, cid, source_id))
    rows = [row for row in listing(db, account, now) if row["status"] not in FINAL
            and instant(row["updated_at"]) <= now]
    if action:
        if "别提醒" in text:
            db.execute("INSERT OR REPLACE INTO pa_item_decline VALUES(?,?,?)", (account, cid, source_id))
        _control(db, account, rows, cid, text, now, action, source_id)
        return
    if re.fullmatch("好[的啊]?[。！]?|同意|确认", text):
        if len(prompts) == 1:
            for item in rows:
                if (item["id"] == prompts[0][0] and item["revision"] == prompts[0][1]
                        and item["status"] == "pending" and not item.get("exception_at")):
                    reason = _transition(item, "accept", {}, now)
                    _replan(db, account, now, item)
                    _save(db, account, item, now, reason, source_id)
        return
    if _meeting_update(db, account, cid, source_id, text, now, rows):
        return
    requested = reminder_intent.requested(text)
    if requested and not change:
        # A double submit may use a different request ID. It never grants a second alert.
        request_key = _key(account, cid, text)
        prior = [r for r in rows if r.get("request_key") == request_key
                 and r["status"] in LIVE and r["remind_at"]
                 and timedelta() <= now - instant(r["created_at"]) <= timedelta(minutes=2)]
        if prior:
            db.executemany("INSERT OR IGNORE INTO pa_item_edges VALUES(?,?,?)",
                           [(account, source_id, r["id"]) for r in prior])
            return
        if meetings.block(db, account, source_id, text, now):
            _replan(db, account, now)
    elif not (requested or re.search(r"帮我跟进|答应|承诺|问我", text)):
        if not meetings.passive_report(text):
            return
        _opportunity(db, account, cid, source_id, text, now, rows)
        protected = {r["source_id"] for r in rows if r.get("meeting")}
        if availability.observe(db, account, source_id, text, now, protected):
            _replan(db, account, now)
            return
    matches = _match(rows, cid, text)
    if NEGATIVE.search(text) and not WAITING.search(text):
        return
    if len(matches) == 1:
        item = matches[0]
        reason = None
        late = re.fullmatch(r"(?:[^，。！？\n]{1,80}的提醒)?(?:晚|延后|推迟)(" + NUMBER + r")(小时|分钟)[吧。]?", text)
        correction = re.search(r"负责人(?:改为|是|改成|更正为)([\w]{1,16})", text)
        if (item["kind"] == "wait" and RECEIVED.search(text)
                and any(label in text for label in item.get("expected", []))):
            reason = _transition(item, "complete", {}, now)
        elif _finished(item, text):
            reason = _transition(item, "complete", {}, now)
        elif item["kind"] == "goal" and re.search("完成|达成", text) and "里程碑" in text:
            item["progress"] += 1
            reason = "用户报告里程碑完成"
        elif correction:
            item["owner"] = correction[1]
            reason = "用户更正负责人"
        elif late and item["status"] in LIVE and (item["remind_at"] or item.get("last_notice_at")):
            delay = number(late[1]) * (60 if late[2] == "小时" else 1)
            try:
                reason = _transition(item, "snooze", {"minutes": delay}, now)
            except ValueError:
                return
            _guard_time(item, _policy(db, account), now)
            if item["status"] == "pending":
                reason = _reason(item)
        elif change and not (item.get("meeting") and meetings.is_edit(text)):
            try:
                reason = _reschedule(db, account, item, text, source_id, now)
            except (ValueError, OverflowError):
                return
        elif item["status"] == "needs_time" and len(text) <= 24 and "提醒" not in text:
            try:
                clock = clock_of(text)
                zone = zone_for(text, fallback=zone_for(item["timezone"]))
                _, _, day, _ = timing(text, now, fallback_zone=zone)
                day = day or (datetime.fromisoformat(item["day"]).astimezone(zone) if item["day"] else None)
                if clock and day:
                    trigger = wall(day, *clock)
                    item.update(status="active", remind_at=iso(trigger), timezone=str(zone))
                    _guard_time(item, _policy(db, account), now)
                    reason = _reason(item)
            except (ValueError, OverflowError):
                return
        elif "报价" in text and re.search(r"收到|到手|为\s*\d|\d+\s*元", text) and item["status"] in LIVE:
            if item["kind"] == "wait":
                reason = _transition(item, "complete", {}, now)
            elif item["prepare"] and _prepare(item, source_id, now, text[:300]):
                reason = "已补充报价并更新内部草稿"
        if reason:
            _replan(db, account, now, item)
            _save(db, account, item, now, reason, source_id)
            return
    if not change and not FINISH.search(text):
        _create(db, account, cid, source_id, text, now)


def _message(item, delayed):
    parts = ["延迟提醒" if delayed else "提醒", item["title"]]
    if item.get("preparation_alert"):
        parts.append("已到建议的准备时间，请先核对缺少的材料")
    if item["kind"] == "wait":
        parts.append("尚未看到相关记录，请确认是否已收到？")
    if item["due_at"]:
        parts.append("约定期限 " + item["due_at"])
    if item["lead"]:
        parts.append("按约定提前提醒")
    if item["draft"]:
        parts.append("可在事项页查看草稿。待补缺口为" + item["gap"])
    return " · ".join(parts)


def control_only(db, account, cid, source_id, text, now):
    """Trusted privacy-disabled turns may reduce existing grants only. Never retain the turn."""
    if not isinstance(text, str) or not source_id or len(text) > 4096:
        return []
    action = reminder_intent.control(text.strip())
    if UNTRUSTED.search(text) or action not in ("stop", "cancel", "pause"):
        return []
    now = instant(now)
    if not db.execute("INSERT OR IGNORE INTO pa_item_seen VALUES(?,?)", (account, source_id)).rowcount:
        return []
    rows = [row for row in listing(db, account, now)
            if row["status"] not in FINAL and instant(row["updated_at"]) <= now]
    return _control(db, account, rows, cid, text, now, "pause" if action == "pause" else "stop")


def note_archived(db, account, item_id, text, now):
    """Place a just-generated notice on its item without re-opening the conversation."""
    now = instant(now)
    row = db.execute("SELECT body FROM pa_items WHERE account=? AND id=?", (account, item_id)).fetchone()
    item = json.loads(row[0]) if row else None
    if (not item or (item["status"] not in LIVE and not (item["status"]=="pending" and item.get("exception_at")))
            or _expired(item, now)
            or text not in (_message(item, True), _message(item, False))):
        raise ValueError("站内提醒已失效")
    if item.get("notice_at") == iso(now) and item.get("notice") == text:
        return item
    if item.get("last_notice_at") != iso(now) or item["updated_at"] != iso(now):
        raise ValueError("提醒与当前事项版本不符")
    item.update(notice=text, notice_at=iso(now))
    return _save(db, account, item, now, "原会话已归档，仅在事项页显示提醒")


def _stale(item, now, when):
    return now - when >= timedelta(days=1) or (
        item["lead"] and item["due_at"] and now >= instant(item["due_at"]))


def _ready(cursor, now, blocked, quiet):
    for row in cursor:
        item = json.loads(row[0])
        if item["cid"] in blocked or item["status"] not in LIVE or not item["remind_at"] or not item["scope"]:
            continue
        if quiet and not item["urgent"] and not _expired(item,now) and not _stale(item,now,instant(item["remind_at"])):
            continue
        yield item


def tick(db, account, now, blocked_cids=()):
    """A due occurrence and its in-app result must be committed atomically by the caller."""
    now = instant(now)
    blocked = frozenset(blocked_cids)
    db.execute("DELETE FROM pa_meeting_ack WHERE account=? AND expires<=?", (account, now.timestamp()))
    rules = _policy(db, account)
    cursor = db.execute("SELECT body FROM pa_items WHERE account=? AND wake<=? ORDER BY wake,id",
                        (account, now.timestamp()))
    # Apply the bound to actionable rows. Deferred reminders must not starve later exceptions.
    rows = list(islice(_ready(cursor,now,blocked,_quiet(rules,now)), 100))
    cursor.close()
    if not rows:
        return []
    today = now.date().isoformat()
    used = db.execute("SELECT count(*) FROM pa_item_sent WHERE account=? AND day=? AND autonomous=1",
                      (account, today)).fetchone()[0]
    results = []
    for item in rows:
        when = instant(item["remind_at"])
        if _expired(item, now):
            item.update(status="expired", remind_at=None, scope=[])
            _save(db, account, item, now, "已到期")
            continue
        auto = item["autonomous"]
        mode = rules.get(item["domain"] + "_mode", rules["mode"])
        if _stale(item,now,when):
            reason = "已过有效提醒窗口"
        elif auto and (used >= rules["daily_limit"] or mode == "quiet"):
            reason = "根据打扰偏好，仅在事项列表显示"
        else:
            key = _key(account, item["id"], iso(when))
            if db.execute("INSERT OR IGNORE INTO pa_item_sent VALUES(?,?,?,?)",
                          (account, key, today, int(auto))).rowcount:
                results.append(dict(key=key, cid=item["cid"], item_id=item["id"],
                                    source_id=item["source_id"], text=_message(item, now - when > timedelta(seconds=60))))
                used += int(auto)
            reason = "已在站内提醒"
            item["last_notice_at"] = iso(now)
        item["remind_at"] = None
        item["urgent"] = False
        if item["recurring"]:
            try:
                anchor = instant(item.get("weekly_anchor", iso(when)))
                following = next_occurrence(anchor, now, item["timezone"], item.get("cadence"))
                if item["due_at"] and item["lead"]:
                    zone = zone_for(item["timezone"])
                    previous = instant(item["due_at"]).astimezone(zone)
                    days = (following.date() - anchor.astimezone(zone).date()).days
                    due = wall(previous + timedelta(days=days), previous.hour, previous.minute)
                    following = shifted(due, item["lead"])
                    item.update(due_at=iso(due), day=iso(due))
                if not _expired(item, following):
                    item["remind_at"] = iso(following)
                    _guard_time(item, rules, now)
                    if item["status"] == "pending":
                        reason = _reason(item)
            except ValueError:
                item["status"] = "needs_time"
                reason = "下次时刻需确认时区"
        _save(db, account, item, now, reason)
    return results


def present(db, account, cid, item_id, now):
    """Record an actual inline proposal display, never a preview or list fetch."""
    now = instant(now)
    row = db.execute("SELECT body FROM pa_items WHERE account=? AND id=?", (account, item_id)).fetchone()
    item = json.loads(row[0]) if row else None
    if (not item or item["cid"] != cid or item["status"] != "pending"
            or _expired(item, now) or item.get("exception_at")):
        raise ValueError("当前不可确认此提议")
    db.execute("INSERT OR IGNORE INTO pa_item_prompt VALUES(?,?,?,?,?)",
               (account, cid, item_id, item["revision"], now.timestamp()))


def prepare_failed(db, account, item_id, revision, error, now):
    """Record bounded retries for transient failures. Offline input requires new evidence."""
    now = instant(now)
    row = db.execute("SELECT body FROM pa_items WHERE account=? AND id=? AND revision=?",
                     (account, item_id, revision)).fetchone()
    item = json.loads(row[0]) if row else None
    if (not item or item["status"] not in LIVE or "draft" not in item["scope"]
            or _expired(item, now) or item.get("attempts", 0) >= 3
            or item.get("retry_at") and instant(item["retry_at"]) > now):
        raise ValueError("当前准备任务已失效或尚未到重试时间")
    return _save(db, account, item, now, _failed(item, error, now))


def _failed(item, error, now):
    item.update(attempts=item.get("attempts", 0) + 1, retry_at=None)
    if error == "offline":
        item["source_unavailable"] = True
        reason = OFFLINE_SOURCE_REASON
    elif error == "timeout" and item["attempts"] < 3:
        item["retry_at"] = iso(now + timedelta(seconds=(10, 60)[item["attempts"] - 1]))
        reason = "准备超时，稍后重试"
    else:
        reason = "准备失败，已停止自动重试，请检查材料或重新委托"
    return reason


def source_unavailable(item):
    return bool(item.get("source_unavailable")) or item.get("reason") == OFFLINE_SOURCE_REASON


def _prepare(item, source, now, material="", retry=False):
    if not item["prepare"] or "draft" not in item["scope"]:
        return False
    unavailable = source_unavailable(item)
    if not retry:
        if material and not unavailable and material in (item["material"], item.get("retry_material")):
            return False
        item.update(attempts=0, retry_at=None)
    try:
        changed = planning.draft(item, source, material)
    except (TimeoutError, FileNotFoundError) as exc:
        code = "timeout" if isinstance(exc, TimeoutError) else "offline"
        item.update(retry_source=source, retry_material=material, _failure=_failed(item, code, now))
        return True
    item.update(retry_at=None, attempts=0)
    item.pop("retry_material", None)
    item.pop("retry_source", None)
    recovered = unavailable and bool(material)
    if recovered:
        item.pop("source_unavailable", None)
        if item.get("reason") == OFFLINE_SOURCE_REASON:
            item.pop("reason")
    return changed or recovered


def retry_one(db, account, now):
    """Only local deterministic formatting runs here. No model calls or I/O under the lock."""
    now = instant(now)
    row = db.execute("""SELECT i.body FROM pa_retry r JOIN pa_items i USING(account,id)
        WHERE r.account=? AND r.due<=? AND NOT EXISTS
        (SELECT 1 FROM pa_hold h WHERE h.account=r.account AND h.cid=json_extract(i.body,'$.cid'))
        ORDER BY r.due,r.id LIMIT 1""", (account, now.timestamp())).fetchone()
    if not row:
        return False
    item = json.loads(row[0])
    db.execute("DELETE FROM pa_retry WHERE account=? AND id=?", (account, item["id"]))
    if item["status"] not in LIVE or _expired(item, now) or "draft" not in item["scope"]:
        return False
    source = item.get("retry_source", item["source_id"])
    _prepare(item, source, now, item.get("retry_material", ""), retry=True)
    _save(db, account, item, now, "准备已恢复，草稿可查看", source)
    return True


def ready_preparations(db, account, now):
    now = instant(now)
    return [item for item in listing(db, account, now)
            if item["status"] in LIVE and "draft" in item["scope"]
            and item.get("retry_at") and instant(item["retry_at"]) <= now]
