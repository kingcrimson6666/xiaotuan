"""Account-gated integration with the product ledger, not the Hermes message store."""
import hashlib
import json
import logging
import re
import threading
from contextlib import closing
from datetime import datetime, timezone
from . import memory, items, briefs, usage, provenance
from .scheduling import instant
import inbox
from store import uid, Error, valid_text

SCHEMA = """
CREATE TABLE IF NOT EXISTS pa_input(seq INTEGER PRIMARY KEY, account TEXT, source TEXT,
    trusted INTEGER, done INTEGER DEFAULT 0, UNIQUE(account,source));
CREATE INDEX IF NOT EXISTS pa_pending ON pa_input(account,done,seq);
CREATE TABLE IF NOT EXISTS pa_commands(account TEXT,key TEXT,digest TEXT,PRIMARY KEY(account,key));
CREATE TABLE IF NOT EXISTS pa_delivery(account TEXT,key TEXT,sid TEXT,item TEXT,PRIMARY KEY(account,key));
CREATE TABLE IF NOT EXISTS pa_briefs(account TEXT,id TEXT,period TEXT,at TEXT,body TEXT,PRIMARY KEY(account,id));
CREATE TABLE IF NOT EXISTS pa_hold(account TEXT,key TEXT,cid TEXT,PRIMARY KEY(account,key));
CREATE TABLE IF NOT EXISTS pa_native(account TEXT,cid TEXT,submission TEXT,sid TEXT,PRIMARY KEY(account,cid,submission));
CREATE TABLE IF NOT EXISTS pa_imported(account TEXT,cid TEXT,submission TEXT,sid TEXT,PRIMARY KEY(account,cid,submission));
CREATE TABLE IF NOT EXISTS pa_schedule(account TEXT,period TEXT,hhmm TEXT,last_day TEXT,PRIMARY KEY(account,period));
"""

class Assistant:
    def __init__(self, store, accounts, clock=None):
        self.store = store
        self.accounts = frozenset(accounts)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._available = threading.Event()
        with store.tx(True) as db:
            memory.initialize(db)
            for statement in (SCHEMA + provenance.SCHEMA).split(";"):
                if statement.strip():
                    db.execute(statement)
            items.initialize(db)
            usage.initialize(db)
            for account in self.accounts:
                self._remove(db, account, provenance.quarantine_legacy(db, account))
                memory.upgrade(db, account)
                db.execute("""INSERT OR IGNORE INTO pa_input(account,source,trusted)
                    SELECT account,id,0 FROM records WHERE account=? AND evidence=1
                    AND role IN ('assistant','user') AND kind IN ('message','history')
                    ORDER BY created_at,rowid""",(account,))
        store.assistant = self

    def enqueue(self,db,account,sid,trusted=False):
        if account in self.accounts:
            row = db.execute("SELECT role,conversation_id,text FROM records WHERE account=? AND id=?",
                             (account,sid)).fetchone()
            if row and row["role"]=="user" and memory.forbidden(db,account,row["conversation_id"],sid,row["text"]):
                provenance.restrict(db, account, sid)
            db.execute("""INSERT INTO pa_input(account,source,trusted) VALUES(?,?,?)
                ON CONFLICT(account,source) DO UPDATE SET trusted=1,done=0
                WHERE excluded.trusted=1 AND pa_input.trusted=0""",(account,sid,int(trusted)))
            if trusted:
                self._available.set()

    def native_history(self, db, account, cid, submission, sid, role):
        if account not in self.accounts:
            return
        if role == "user" and submission:
            db.execute("INSERT OR IGNORE INTO pa_imported VALUES(?,?,?,?)", (account,cid,submission,sid))
            if provenance.private_turn(db, account, cid, submission):
                provenance.restrict(db, account, sid)
                return
        provenance.native(self, db, account, cid, submission, sid if role == "assistant" else None)

    def product_answer(self, db, account, cid, answer, dispatch):
        if account in self.accounts:
            provenance.product(self, db, account, cid, answer, dispatch)

    def dispatch_input(self, db, account, sid, part, original, *, continued):
        if account not in self.accounts:
            return
        if continued:
            # A confirmed continuation is another copy of an existing instruction.
            # Keep this marker across backfill and never replay the grant.
            db.execute("""INSERT INTO pa_input(account,source,trusted,done) VALUES(?,?,0,1)
                          ON CONFLICT(account,source) DO UPDATE SET done=1""", (account, sid))
            return
        trusted = part.strip() == original.strip()
        if not trusted and (not memory.sanitize(original) or memory.private(original)):
            # Splitting must not discard an opt-out attached to the whole turn.
            provenance.restrict(db, account, sid)
            return
        if not trusted and len(original) <= 4096 and not items.UNTRUSTED.search(original):
            from intelligence import independent_reminder
            trusted = bool(memory.sanitize(original)) and independent_reminder(original, part)
        self.enqueue(db, account, sid, trusted)

    def handoff(self, db, a, did, target, at, *, moved=None):
        if a not in self.accounts:
            return
        source = db.execute("""SELECT r.id,r.conversation_id,r.text FROM records r
            WHERE r.account=? AND r.dispatch_id=? AND r.role='user' ORDER BY r.rowid LIMIT 1""",
            (a, did)).fetchone()
        if not source:
            return
        sid, old, text = source
        if memory.forbidden(db, a, target, sid, text) or memory.forbidden(db, a, old, sid, text):
            # Moving the message must never defeat either conversation's opt-out.
            if db.execute("SELECT 1 FROM pa_mem_rules WHERE account=? AND kind='cid' AND key IN (?,?)",
                          (a, old, target)).fetchone():
                db.execute("""INSERT OR IGNORE INTO pa_mem_sources(account,source_id,cid,role,at,blocked)
                              VALUES(?,?,?,'user',?,1)""", (a, sid, old, at))
                self.invalidate(db, a, sid)
                self.dispatch_input(db, a, sid, text, text, continued=True)
            return
        if moved == sid:
            db.execute("UPDATE pa_mem_sources SET cid=? WHERE account=? AND source_id=?", (target, a, sid))
            db.execute("UPDATE pa_item_origin SET cid=? WHERE account=? AND source=?", (target, a, sid))
            db.execute("UPDATE pa_hold SET cid=? WHERE account=? AND key=? AND cid=?", (target, a, sid, old))
        items.retarget(db, a, sid, target, at)
        self.store.event(db, a, "assistant_change")

    def _guard(self,account):
        if account not in self.accounts:
            raise Error(404,"该账号未启用个人助理")

    def _remove(self,db,a,sids):
        for sid in provenance.revoke(db,a,sids):
            for item_id in items.forget(db,a,sid,self.clock()):
                db.execute("""UPDATE records SET text='关联资料已移除' WHERE account=? AND id IN
                    (SELECT sid FROM pa_delivery WHERE account=? AND item=?)""",(a,a,item_id))
                db.execute("DELETE FROM pa_delivery WHERE account=? AND item=?",(a,item_id))

    def invalidate(self,db,a,sid):
        if a not in self.accounts:
            return
        db.execute("DELETE FROM pa_input WHERE account=? AND source=?",(a,sid))
        memory.invalidate(db,a,sid)
        db.execute("DELETE FROM pa_imported WHERE account=? AND sid=?",(a,sid))
        self._remove(db,a,[sid])

    def _process(self,db,a,row):
        cid,sid,text,at,role = (row[k] for k in ("conversation_id","id","text","created_at","role"))
        if not memory.forbidden(db,a,cid,sid,text):
            candidate = memory.input_evidence(text, row["whole_turn"])
            if candidate is not None:
                memory.ingest(db,a,cid,sid,role,candidate,at)
            if row["trusted"] and role=="user":
                items.ingest(db,a,cid,sid,role,text,at)
                if row["dispatch_id"]:
                    target = db.execute("SELECT target_id FROM dispatches WHERE account=? AND id=?",
                                        (a, row["dispatch_id"])).fetchone()
                    if target and target[0] and target[0] != cid:
                        self.handoff(db, a, row["dispatch_id"], target[0], self.clock().isoformat())
        elif row["trusted"] and role=="user":
            items.control_only(db,a,cid,sid,text,at)
        db.execute("UPDATE pa_input SET done=1 WHERE account=? AND source=?",(a,sid))

    def _deliver(self,db,a,notice,now):
        cid=notice["cid"]
        conv=self.store.conv(db,a,cid)
        if conv["archived"]:
            items.note_archived(db,a,notice["item_id"],notice["text"],now)
            return
        rid=uid()
        if db.execute("SELECT 1 FROM pa_delivery WHERE account=? AND key=?",(a,notice["key"])).fetchone():
            return
        db.execute("INSERT INTO requests VALUES(?,?,?,?,?,?,?)",(a,rid,cid,"","[]","Asia/Shanghai",now))
        sid=self.store.record(db,a,cid,rid,None,"assistant",notice["text"],now,kind="assistant_notice")
        inbox.register(db,a,cid,sid,now)
        db.execute("INSERT INTO pa_delivery VALUES(?,?,?,?)",(a,notice["key"],sid,notice["item_id"]))
        self.store.event(db,a,"assistant_result",rid,cid)

    def _brief(self,a,period,now,command=None):
        if period not in ("day","evening","week","month","quarter","year"):
            raise ValueError("回顾周期无效")
        local=instant(now)
        day=local.date().isoformat()
        # Read without a long transaction even on rollback-journal SQLite.
        # Reject a mixed snapshot on the same connection before publication.
        with closing(self.store.connect()) as db:
            for _ in range(3):
                version=db.execute("PRAGMA data_version").fetchone()[0]
                if command:
                    key,digest=command
                    prior=db.execute("SELECT digest FROM pa_commands WHERE account=? AND key=?",(a,key)).fetchone()
                    if prior:
                        if prior[0]!=digest:
                            raise Error(409,"该操作编号已使用")
                        return
                elif not db.execute("""SELECT 1 FROM pa_schedule WHERE account=? AND period=?
                    AND hhmm=? AND last_day IS NOT ?""",(a,period,local.strftime("%H:%M"),day)).fetchone():
                    return
                result=briefs.generate(db,a,period,now)
                encoded=json.dumps(result,ensure_ascii=False)
                db.execute("BEGIN IMMEDIATE")
                if db.execute("PRAGMA data_version").fetchone()[0]!=version:
                    db.rollback()
                    continue
                if command:
                    db.execute("INSERT INTO pa_commands VALUES(?,?,?)",(a,key,digest))
                else:
                    db.execute("UPDATE pa_schedule SET last_day=? WHERE account=? AND period=?",(day,a,period))
                db.execute("INSERT INTO pa_briefs VALUES(?,?,?,?,?)",(a,uid(),period,now,encoded))
                self.store.event(db,a,"assistant_change")
                db.commit()
                return
        if command:
            raise Error(409,"资料正在变化，请刷新后重试")

    def tick(self):
        count=0
        now=self.clock().isoformat()
        for a in self.accounts:
            with self.store.tx(True) as db:
                batch=db.execute("""SELECT r.*,j.trusted,q.text whole_turn FROM pa_input j JOIN records r ON
                    r.account=j.account AND r.id=j.source LEFT JOIN requests q ON q.account=r.account
                    AND q.id=r.request_id AND r.role='user' AND r.dispatch_id IS NOT NULL AND q.text<>r.text
                    WHERE j.account=? AND j.done=0
                    ORDER BY j.trusted DESC,j.seq LIMIT 16""",(a,)).fetchall()
                for row in batch:
                    db.execute("SAVEPOINT pa_step")
                    try:
                        self._process(db,a,row)
                    except (ValueError, TypeError, OverflowError, KeyError):
                        db.execute("ROLLBACK TO pa_step")
                        db.execute("UPDATE pa_input SET done=-1 WHERE account=? AND source=?",(a,row["id"]))
                        if row["trusted"]:
                            db.execute("INSERT OR IGNORE INTO pa_hold VALUES(?,?,?)",(a,row["id"],row["conversation_id"]))
                    finally:
                        db.execute("RELEASE pa_step")
                count+=len(batch)
                if batch:
                    self.store.event(db,a,"assistant_change")
                if any(r["trusted"] for r in batch):
                    continue
                if items.retry_one(db,a,now):
                    self.store.event(db,a,"assistant_change")
                blocked=[r[0] for r in db.execute("SELECT DISTINCT cid FROM pa_hold WHERE account=?",(a,))]
                for notice in items.tick(db,a,now,blocked_cids=blocked):
                    self._deliver(db,a,notice,now)
                local=instant(now)
                periods=db.execute("""SELECT period FROM pa_schedule WHERE account=? AND hhmm=?
                    AND last_day IS NOT ?""",(a,local.strftime("%H:%M"),local.date().isoformat())).fetchall()
            for schedule in periods:
                self._brief(a,schedule["period"],now)
        return count

    def run(self,closing):
        while not closing.is_set():
            self._available.clear()
            try:
                if self.tick():
                    continue
            except Exception:
                logging.getLogger(__name__).exception("Assistant scheduler error")
            self._available.wait(1)

    def state(self,account):
        self._guard(account)
        now=self.clock().isoformat()
        with self.store.tx() as db:
            deliveries=[dict(r) for r in db.execute("""SELECT r.id,r.text,r.conversation_id cid,r.created_at at_time,
                d.item item_id,i.seq FROM pa_delivery d JOIN records r ON r.account=d.account AND r.id=d.sid
                JOIN inbox_results i ON i.account=d.account AND i.record_id=d.sid WHERE d.account=?
                ORDER BY i.seq DESC LIMIT 200""",(account,))]
            for d in deliveries:
                d["at"]=d.pop("at_time")
            reports=[dict(json.loads(r["body"]),id=r["id"],at=r["at"],period=r["period"]) for r in
                db.execute("SELECT * FROM pa_briefs WHERE account=? ORDER BY rowid DESC LIMIT 30",(account,))]
            failed=db.execute("SELECT count(*) FROM pa_input WHERE account=? AND done=-1",(account,)).fetchone()[0]
            return dict(failed_inputs=failed,memories=memory.listing(db,account,now,limit=500),items=items.listing(db,account,now),
                        briefs=reports,deliveries=deliveries,settings=items._policy(db,account),
                        schedule=dict(db.execute("SELECT period,hhmm FROM pa_schedule WHERE account=?",(account,))),
                        usage=usage.summary(db,account,now))

    def command(self,account,body):
        self._guard(account)
        key=valid_text(body["command_id"],"操作编号",256)
        action=body["action"]
        target=body.get("target_id","")
        payload=body.get("payload",{})
        if not isinstance(payload,dict) or not isinstance(target,str):
            raise ValueError("操作参数无效")
        payload=dict(payload)
        if body.get("expected_revision") is not None:
            payload["revision"]=body["expected_revision"]
        now=self.clock().isoformat()
        digest=hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest()
        if action=="brief":
            self._brief(account,payload.get("period","day"),now,(key,digest))
            return self.state(account)
        with self.store.tx(True) as db:
            prev=db.execute("SELECT digest FROM pa_commands WHERE account=? AND key=?",(account,key)).fetchone()
            if prev and prev[0]!=digest:
                raise Error(409,"该操作编号已使用")
            if not prev:
                db.execute("INSERT INTO pa_commands VALUES(?,?,?)",(account,key,digest))
                try:
                    self._apply(db,account,action,target,payload,now)
                except ValueError as exc:
                    if "已变更" in str(exc):
                        raise Error(409,str(exc)) from exc
                    raise
                self.store.event(db,account,"assistant_change")
        return self.state(account)

    def _apply(self,db,a,action,target,payload,now):
        if action in ("forget","correct","disable_source"):
            result=memory.command(db,a,action,target,payload,now)
            affected=set(result["source_ids"])
            if action=="disable_source":
                affected.update(r[0] for r in db.execute("SELECT source_id FROM pa_mem_sources WHERE account=? AND cid=?",(a,target)))
                affected.update(r[0] for r in db.execute("SELECT source FROM pa_item_origin WHERE account=? AND cid=?",(a,target)))
                affected.update(r[0] for r in db.execute("SELECT id FROM records WHERE account=? AND conversation_id=? AND evidence=1",(a,target)))
            self._remove(db,a,affected)
        elif action=="settings":
            if "background_tokens" in payload:
                usage.configure(db,a,payload["background_tokens"])
            items.set_policy(db,a,payload)
            for period in ("day","evening"):
                if period in payload:
                    hhmm=payload[period]
                    if hhmm is None or hhmm == "":
                        db.execute("DELETE FROM pa_schedule WHERE account=? AND period=?",(a,period))
                    elif isinstance(hhmm,str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",hhmm):
                        db.execute("""INSERT INTO pa_schedule VALUES(?,?,?,NULL) ON CONFLICT(account,period)
                                      DO UPDATE SET hhmm=excluded.hhmm""",(a,period,hhmm))
                    else:
                        raise ValueError("时间无效")
        elif action in ("native_turn","native_control"):
            conv=self.store.conv(db,a,target)
            if conv["kind"]!="child":
                raise Error(400,"仅支持原生二级会话")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hermes_bindings'").fetchone():
                from native_sync import bound_conversation
                if bound_conversation(db, a, payload.get("stored_id"), desktop=True) != target:
                    raise Error(403,"原生会话绑定不匹配")
            sub=valid_text(payload["submission_id"],"原生提交编号",256)
            text=valid_text(payload["text"])
            if action=="native_control":
                if not db.execute("SELECT 1 FROM pa_native WHERE account=? AND cid=? AND submission=?",(a,target,sub)).fetchone():
                    db.execute("INSERT OR IGNORE INTO pa_hold VALUES(?,?,?)",(a,sub,target))
                return
            if not db.execute("SELECT 1 FROM pa_native WHERE account=? AND cid=? AND submission=?",(a,target,sub)).fetchone():
                if (memory.sanitize(text) and not memory.private(text)
                        and not provenance.private_turn(db,a,target,sub)):
                    prior=db.execute("""SELECT r.id,r.text FROM pa_imported p JOIN records r ON r.account=p.account
                        AND r.id=p.sid WHERE p.account=? AND p.cid=? AND p.submission=?""",(a,target,sub)).fetchone()
                    if prior:
                        if prior["text"]!=text:
                            raise Error(409,"消息与原生记录不一致")
                        sid=prior["id"]
                    else:
                        rid=uid()
                        db.execute("INSERT INTO requests VALUES(?,?,?,?,?,?,?)",(a,rid,target,"","[]","Asia/Shanghai",now))
                        sid=self.store.record(db,a,target,rid,None,"user",text,now,kind="native_receipt",show=False)
                    db.execute("INSERT INTO pa_native VALUES(?,?,?,?)",(a,target,sub,sid))
                    self.enqueue(db,a,sid,True)
                    provenance.native(self, db, a, target, sub)
                else:
                    db.execute("INSERT OR IGNORE INTO pa_private_turn VALUES(?,?,?)",(a,target,sub))
                    # The raw desktop receipt can arrive after a normalized transcript.
                    affected = {r[0] for r in db.execute("""SELECT sid FROM pa_imported
                        WHERE account=? AND cid=? AND submission=? UNION SELECT answer FROM pa_answer_origin
                        WHERE account=? AND cid=? AND submission=?""", (a,target,sub,a,target,sub))}
                    for sid in affected:
                        provenance.restrict(db, a, sid)
                        memory.invalidate(db, a, sid)
                    self._remove(db,a,affected)
                    items.control_only(db,a,target,sub,text,now)
            db.execute("DELETE FROM pa_hold WHERE account=? AND key=? AND cid=?",(a,sub,target))
        else:
            items.command(db,a,action,target,payload,now)
