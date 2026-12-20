"""Account-scoped conversation ledger. All mutations and their events commit together."""
import json
import sqlite3
import uuid
import inbox
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from security.materials import MATERIALS_LABEL
from security.source_guard import bind_workspace_fence, check_workspace_fence, workspace_fence


class Error(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def uid():
    return uuid.uuid4().hex


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def require(row):
    if row is None:
        raise Error(404, "记录不存在")
    return dict(row)


def valid_text(value, name="正文", limit=100000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise Error(400, name + "无效")
    return value


SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations(
 account TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('main','child')),
 main_id TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
 archived INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL,
 PRIMARY KEY(account,id), FOREIGN KEY(account,main_id) REFERENCES conversations(account,id));
CREATE UNIQUE INDEX IF NOT EXISTS one_main ON conversations(account) WHERE kind='main';
CREATE TABLE IF NOT EXISTS requests(
 account TEXT NOT NULL, id TEXT NOT NULL, entry_id TEXT NOT NULL, text TEXT NOT NULL,
 params TEXT NOT NULL, timezone TEXT NOT NULL, created_at TEXT NOT NULL,
 PRIMARY KEY(account,id), FOREIGN KEY(account,entry_id) REFERENCES conversations(account,id));
CREATE TABLE IF NOT EXISTS dispatches(
 seq INTEGER PRIMARY KEY, account TEXT NOT NULL, id TEXT NOT NULL, request_id TEXT NOT NULL,
 text TEXT NOT NULL, action TEXT NOT NULL, target_id TEXT, pending_target_id TEXT,
 candidates TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
 submission_id TEXT, result_id TEXT, error TEXT, sources TEXT NOT NULL DEFAULT '[]',
 UNIQUE(account,id), FOREIGN KEY(account,request_id) REFERENCES requests(account,id),
 FOREIGN KEY(account,target_id) REFERENCES conversations(account,id),
 FOREIGN KEY(account,pending_target_id) REFERENCES conversations(account,id));
CREATE INDEX IF NOT EXISTS dispatches_for_request ON dispatches(account,request_id,seq);
CREATE TABLE IF NOT EXISTS attempts(
 seq INTEGER PRIMARY KEY, account TEXT NOT NULL, id TEXT NOT NULL, dispatch_id TEXT NOT NULL,
 target_id TEXT NOT NULL, text TEXT NOT NULL, status TEXT NOT NULL, superseded INTEGER NOT NULL DEFAULT 0,
 result_id TEXT, error TEXT, UNIQUE(account,id),
 FOREIGN KEY(account,dispatch_id) REFERENCES dispatches(account,id),
 FOREIGN KEY(account,target_id) REFERENCES conversations(account,id));
CREATE INDEX IF NOT EXISTS fifo ON attempts(account,target_id,status,seq);
CREATE TABLE IF NOT EXISTS retry_positions(
 account TEXT NOT NULL, attempt_id TEXT NOT NULL, position INTEGER NOT NULL, PRIMARY KEY(account,attempt_id),
 FOREIGN KEY(account,attempt_id) REFERENCES attempts(account,id));
CREATE TABLE IF NOT EXISTS records(
 account TEXT NOT NULL, id TEXT NOT NULL, conversation_id TEXT NOT NULL, request_id TEXT NOT NULL,
 dispatch_id TEXT, role TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL,
 evidence INTEGER NOT NULL DEFAULT 0, kind TEXT NOT NULL DEFAULT 'message',
 PRIMARY KEY(account,id), FOREIGN KEY(account,conversation_id) REFERENCES conversations(account,id),
 FOREIGN KEY(account,request_id) REFERENCES requests(account,id));
CREATE INDEX IF NOT EXISTS evidence_by_window ON records(account,conversation_id,created_at);
CREATE INDEX IF NOT EXISTS record_by_dispatch ON records(account,dispatch_id,role) WHERE dispatch_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS timeline_items(
 seq INTEGER PRIMARY KEY, account TEXT NOT NULL, conversation_id TEXT NOT NULL, record_id TEXT NOT NULL,
 UNIQUE(account,conversation_id,record_id), FOREIGN KEY(account,record_id) REFERENCES records(account,id),
 FOREIGN KEY(account,conversation_id) REFERENCES conversations(account,id));
CREATE INDEX IF NOT EXISTS timeline_page ON timeline_items(account,conversation_id,seq);
CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY, account TEXT NOT NULL, kind TEXT NOT NULL, request_id TEXT,
 conversation_id TEXT, dispatch_id TEXT, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS event_page ON events(account,id);
CREATE INDEX IF NOT EXISTS event_by_request ON events(account,request_id,kind,id);
CREATE TABLE IF NOT EXISTS routing_jobs(
 seq INTEGER PRIMARY KEY, account TEXT NOT NULL, request_id TEXT NOT NULL, UNIQUE(account,request_id),
 FOREIGN KEY(account,request_id) REFERENCES requests(account,id));
CREATE TABLE IF NOT EXISTS decisions(
 account TEXT NOT NULL, key TEXT NOT NULL, params TEXT NOT NULL, request_id TEXT NOT NULL,
 PRIMARY KEY(account,key),FOREIGN KEY(account,request_id) REFERENCES requests(account,id));
CREATE TABLE IF NOT EXISTS history_cursors(
 account TEXT NOT NULL, conversation_id TEXT NOT NULL, cursor TEXT, PRIMARY KEY(account,conversation_id),
 FOREIGN KEY(account,conversation_id) REFERENCES conversations(account,id));
CREATE TABLE IF NOT EXISTS history_rows(
 account TEXT NOT NULL, conversation_id TEXT NOT NULL, raw_id TEXT NOT NULL, source_id TEXT,
 imported INTEGER NOT NULL, PRIMARY KEY(account,conversation_id,raw_id),
 FOREIGN KEY(account,conversation_id) REFERENCES conversations(account,id),
 FOREIGN KEY(account,source_id) REFERENCES records(account,id));
CREATE TABLE IF NOT EXISTS rebuilding_history(
 account TEXT NOT NULL, conversation_id TEXT NOT NULL, PRIMARY KEY(account,conversation_id));
CREATE TABLE IF NOT EXISTS rebuilt_rows(
 account TEXT NOT NULL, conversation_id TEXT NOT NULL, raw_id TEXT NOT NULL, PRIMARY KEY(account,conversation_id,raw_id));
CREATE TABLE IF NOT EXISTS native_projection(
 account TEXT NOT NULL, conversation_id TEXT NOT NULL, product_title TEXT NOT NULL, product_archived INTEGER NOT NULL,
 native_title TEXT NOT NULL, native_archived INTEGER NOT NULL, PRIMARY KEY(account,conversation_id),
 FOREIGN KEY(account,conversation_id) REFERENCES conversations(account,id));
CREATE TABLE IF NOT EXISTS native_segments(
 account TEXT NOT NULL, conversation_id TEXT NOT NULL, logical_id TEXT NOT NULL, stored_id TEXT NOT NULL,
 PRIMARY KEY(account,conversation_id), UNIQUE(account,stored_id),
 FOREIGN KEY(account,conversation_id) REFERENCES conversations(account,id));
CREATE TABLE IF NOT EXISTS summary_scopes(
 account TEXT NOT NULL, dispatch_id TEXT NOT NULL, scope TEXT NOT NULL, PRIMARY KEY(account,dispatch_id),
 FOREIGN KEY(account,dispatch_id) REFERENCES dispatches(account,id));
"""


class Store:
    assistant = None
    def __init__(self, path, *, source_fence=None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self.source_fence = Path(source_fence) if source_fence is not None else None
        with self._write_fence() as lock_identity:
            db = self.connect()
            try:
                check_workspace_fence(db, lock_identity, allow_unbound=True)
                # Hermes also falls back to a rollback journal on older SQLite builds.
                mode = "WAL" if sqlite3.sqlite_version_info >= (3, 51, 3) else "DELETE"
                db.execute("PRAGMA journal_mode=" + mode)
                if db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1, 2):
                    raise RuntimeError("Unsupported conversation ledger schema")
                db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + inbox.SCHEMA)
                bind_workspace_fence(db, lock_identity)
                inbox.initialize(db,timestamp())
                import special_sessions
                special_sessions.initialize(self,db)
                db.execute("PRAGMA user_version=2")
                db.commit()
            finally:
                db.close()

    def _write_fence(self):
        return workspace_fence(self.source_fence, exclusive=True) if self.source_fence is not None else nullcontext()

    def connect(self):
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextmanager
    def tx(self, write=False):
        with self._write_fence() if write else nullcontext() as lock_identity:
            db = self.connect()
            try:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if write:
                    check_workspace_fence(db, lock_identity)
                else:
                    db.execute("PRAGMA query_only=ON")
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise
            finally:
                db.close()

    def event(self, db, account, kind, request_id=None, conversation_id=None, dispatch_id=None):
        return db.execute("INSERT INTO events(account,kind,request_id,conversation_id,dispatch_id,created_at) VALUES(?,?,?,?,?,?)",
                          (account,kind,request_id,conversation_id,dispatch_id,timestamp())).lastrowid

    def conv(self, db, account, cid, active=False):
        row = require(db.execute("""SELECT c.*,s.purpose FROM conversations c LEFT JOIN special_sessions s
                      ON (s.account,s.conversation_id)=(c.account,c.id) WHERE c.account=? AND c.id=?""",
                      (account,cid)).fetchone())
        row.pop("account")
        row["archived"] = bool(row["archived"])
        if db.execute("SELECT 1 FROM inbox_native_unavailable WHERE account=? AND conversation_id=?",
                      (account,cid)).fetchone() and active:
            raise Error(404,"会话不可用")
        if active and row["archived"]:
            raise Error(409,"请先恢复此会话")
        return row

    def new_conv(self, db, account, title, main_id=None, created_at=None):
        title = valid_text(title,"标题",256).strip()
        cid = uid()
        at = created_at or timestamp()
        db.execute("INSERT INTO conversations(account,id,kind,main_id,title,updated_at,created_at) VALUES(?,?,?,?,?,?,?)",
                   (account,cid,"child" if main_id else "main",main_id or cid,title,at,at))
        self.event(db,account,"conversation",conversation_id=cid)
        return self.conv(db,account,cid)

    def main(self, db, account):
        row = db.execute("SELECT id FROM conversations WHERE account=? AND kind='main'",(account,)).fetchone()
        return row["id"] if row else self.new_conv(db,account,"主会话")["id"]

    def open(self, account):
        with self.tx() as db:
            existing = db.execute("SELECT id FROM conversations WHERE account=? AND kind='main'",
                                  (account,)).fetchone()
            if existing:
                return self._workspace(db,account,existing[0])
        # Only first use needs a writer. Recheck after another client may have created it.
        with self.tx(True) as db:
            return self._workspace(db,account,self.main(db,account))

    def _workspace(self, db, account, main_id):
        conversations = self.directory(db,account)
        cursor = db.execute("SELECT coalesce(max(id),0) FROM events WHERE account=?",(account,)).fetchone()[0]
        recent,pins = inbox.selection(conversations)
        return {"main_id":main_id,"conversations":conversations,"cursor":cursor,"recent_ids":recent,
                "pinned_ids":pins,"pins_initialized":self.pins_initialized(db,account)}

    def directory(self,db,account):
        return [inbox.public(row) for row in db.execute(inbox.SELECT+inbox.ORDER,(account,))]

    def search_conversations(self, account, q="", offset=0, limit=50):
        if (not isinstance(q, str) or len(q) > 1000 or type(offset) is not int
                or not 0 <= offset <= 2**63 - 1 or type(limit) is not int or not 1 <= limit <= 500):
            raise Error(400, "搜索或分页参数无效")
        with self.tx() as db:
            return inbox.search_page(db, account, q.strip(), offset, limit)

    def mark_read(self,account,cid,seq):
        if type(seq) is not int or seq<=0 or seq>2**53-1:
            raise Error(400,"已读位置无效")
        with self.tx(True) as db:
            self.conv(db,account,cid)
            ack=db.execute("SELECT returned_at,seq FROM inbox_results WHERE account=? AND conversation_id=? AND seq=?",
                           (account,cid,seq)).fetchone()
            if not ack:
                raise Error(404,"回复不存在")
            latest=db.execute("""SELECT returned_at,seq FROM inbox_results WHERE account=? AND conversation_id=?
                              ORDER BY returned_at DESC,seq DESC LIMIT 1""",(account,cid)).fetchone()
            # An earlier transcript row may be first discovered after a newer
            # reply is already indexed. Seeing it cannot acknowledge that reply.
            if seq<=latest["seq"] and inbox.advance(db,account,cid,seq):
                self.event(db,account,"read",conversation_id=cid)
            return inbox.public(require(db.execute(inbox.SELECT+" AND c.id=?",(account,cid)).fetchone()))

    @staticmethod
    def pins_initialized(db,account):
        return bool(db.execute("SELECT 1 FROM inbox_pin_settings WHERE account=?",(account,)).fetchone())

    def set_pins(self,account,ids,initialize_only=False):
        if not isinstance(ids,list) or not all(isinstance(cid,str) for cid in ids) or type(initialize_only) is not bool:
            raise Error(400,"置顶顺序无效")
        with self.tx(True) as db:
            if not initialize_only or not self.pins_initialized(db,account):
                ordered=list(dict.fromkeys(ids))
                for cid in ordered:
                    c=require(db.execute(inbox.SELECT+" AND c.id=?",(account,cid)).fetchone())
                    if c["kind"]!="child" or c["archived"]:
                        raise Error(409,"仅活动二级会话可以置顶")
                db.execute("DELETE FROM inbox_pins WHERE account=?",(account,))
                db.executemany("INSERT INTO inbox_pins VALUES(?,?,?)",
                               [(account,cid,i) for i,cid in enumerate(ordered)])
                db.execute("INSERT OR IGNORE INTO inbox_pin_settings VALUES(?)",(account,))
                self.event(db,account,"pins")
            _,pins=inbox.selection(self.directory(db,account))
            return {"pinned_ids":pins,"pins_initialized":True}

    def create(self, account, title):
        with self.tx(True) as db:
            return self.new_conv(db,account,title,self.main(db,account))

    def register_existing(self,account,conversation_id,title):
        """Register a logical Hermes session whose ownership the operator has verified."""
        valid_text(conversation_id,"会话编号",256)
        with self.tx(True) as db:
            main=self.main(db,account)
            at=timestamp()
            db.execute("""INSERT OR IGNORE INTO conversations(account,id,kind,main_id,title,updated_at,created_at)
                       VALUES(?,?,'child',?,?,?,?)""",(account,conversation_id,main,valid_text(title,"标题",256),at,at))
            db.execute("INSERT OR IGNORE INTO history_cursors(account,conversation_id) VALUES(?,?)",(account,conversation_id))
            self.event(db,account,"conversation",conversation_id=conversation_id)
            return self.conv(db,account,conversation_id)

    def patch(self, account, cid, expected_version, title=None, archived=None):
        with self.tx(True) as db:
            old = self.conv(db,account,cid)
            if old["version"] != expected_version:
                raise Error(409,"会话已更新，请刷新")
            if archived is not None and not isinstance(archived,bool):
                raise Error(400,"归档参数无效")
            if old["kind"]=="main" and archived:
                raise Error(409,"主会话必须保留")
            if archived:
                db.execute("DELETE FROM inbox_pins WHERE account=? AND conversation_id=?",(account,cid))
            db.execute("UPDATE conversations SET title=?,archived=?,version=version+1,updated_at=? WHERE account=? AND id=?",
                       (old["title"] if title is None else valid_text(title,"标题",256).strip(),
                        old["archived"] if archived is None else archived,timestamp(),account,cid))
            self.event(db,account,"conversation",conversation_id=cid)
            return self.conv(db,account,cid)

    def record(self, db, account, cid, rid, did, role, text, at, evidence=False, kind="message", show=True):
        sid = uid()
        db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (account,sid,cid,rid,did,role,text,at,evidence,kind))
        if show:
            self.display(db,account,cid,sid)
        if self.assistant and evidence and kind in ("message","history") and role in ("user","assistant"):
            self.assistant.enqueue(db,account,sid)
        return sid

    def display(self, db, account, cid, sid):
        db.execute("INSERT OR IGNORE INTO timeline_items(account,conversation_id,record_id) VALUES(?,?,?)",
                   (account,cid,sid))

    def final_answer(self,db,account,cid,rid,did,aid,text,at,*,evidence,completed,kind,show):
        # A transcript may arrive first. Retain the native source's public ID and
        # read position when the gateway confirms that this attempt owns it.
        link=db.execute("""SELECT l.raw_id,h.source_id FROM inbox_native_links l LEFT JOIN history_rows h
            ON (h.account,h.conversation_id,h.raw_id)=(l.account,l.conversation_id,l.raw_id)
            WHERE l.account=? AND l.conversation_id=? AND l.submission_id=?""",(account,cid,aid)).fetchone()
        sid=link["source_id"] if link else None
        if sid:
            db.execute("""UPDATE records SET request_id=?,dispatch_id=?,text=?,evidence=?,kind=?
                       WHERE account=? AND id=?""",(rid,did,text,evidence,kind,account,sid))
            if not show:
                db.execute("DELETE FROM timeline_items WHERE account=? AND conversation_id=? AND record_id=?",
                           (account,cid,sid))
        else:
            sid=self.record(db,account,cid,rid,did,"assistant",text,at,evidence,kind,show)
        if link:
            db.execute("INSERT OR REPLACE INTO history_rows VALUES(?,?,?,?,0)",(account,cid,link["raw_id"],sid))
        if completed:
            inbox.register(db,account,cid,sid,at)
            if self.assistant and evidence and kind=="result":
                self.assistant.product_answer(db,account,cid,sid,did)
        return sid

    def source_in(self, db, account, sid):
        data = require(db.execute("SELECT * FROM records WHERE account=? AND id=?",(account,sid)).fetchone())
        data.pop("account")
        data.update(self.result_location(db,account,sid))
        return data

    @staticmethod
    def result_locations(db, account, ids):
        # json_each keeps a 500-item page below the SQLite bound-parameter limit.
        if not ids:
            return {}
        rows = db.execute("""
            SELECT k.value AS id,
                (SELECT seq FROM inbox_results WHERE account=? AND record_id=k.value) AS result_seq,
                (SELECT raw_id FROM history_rows WHERE account=? AND source_id=k.value LIMIT 1) AS native_row_id
            FROM json_each(?) k
        """, (account, account, json.dumps(ids)))
        return {row["id"]: {"result_seq": row["result_seq"], "native_row_id": row["native_row_id"]}
                for row in rows}

    @staticmethod
    def result_location(db, account, sid):
        return Store.result_locations(db, account, [sid])[sid]

    def source(self,account,sid):
        with self.tx() as db:
            return self.source_in(db,account,sid)

    _DISPATCH = """
        SELECT d.*, r.text AS result, r.conversation_id AS result_conversation
        FROM dispatches d LEFT JOIN records r ON (r.account,r.id)=(d.account,d.result_id)
        WHERE d.account=?
    """

    def dispatch(self, db, account, did):
        row = db.execute(self._DISPATCH + " AND d.id=?", (account, did)).fetchone()
        return self._public_dispatch(db, account, row)

    def _public_dispatch(self, db, account, row):
        data = require(row)
        if data.pop("result_conversation") is None and data["result_id"]:
            raise Error(404, "记录不存在")
        for key in ("candidates","sources"):
            data[key] = json.loads(data[key])
        if data["status"] == "failed" and data["error"]:
            from security.model_failure import TURN_NOTICES
            for code, notice in TURN_NOTICES.items():
                if data["error"] == notice:
                    data["error_code"] = code
                    break
        if data["action"] == "summary" and data["result"]:
            from weekly_report import EXCERPT_SUFFIX, display_journal, from_journal
            metadata = {r[0]:tuple(r[1:]) for r in db.execute("""
                SELECT r.id,r.conversation_id,c.title,r.created_at,r.rowid,
                       CASE WHEN ? AND length(r.text)>520 THEN r.text END
                FROM json_each(?) s
                JOIN records r ON r.account=? AND r.id=s.value
                JOIN conversations c ON (c.account,c.id)=(r.account,r.conversation_id)""",
                (EXCERPT_SUFFIX in data["result"],json.dumps(data["sources"]),account))}
            if metadata and self.personal(account):
                from assistant import provenance
                disabled,masked = provenance.routing_filters(db,account)
                masked.update(disabled)
                metadata = {sid:(cid,provenance.safe_title(cid,title,masked),*rest)
                            for sid,(cid,title,*rest) in metadata.items()}
            data["source_conversations"] = {sid:item[0] for sid,item in metadata.items()}
            data["topics"] = from_journal(data["result"],data["sources"],metadata)
            if data["topics"]:
                data["result"] = display_journal(data["result"])
        data.pop("account")
        return data

    def req(self, db, account, rid):
        data = require(db.execute("SELECT id,entry_id,text,created_at,timezone FROM requests WHERE account=? AND id=?",(account,rid)).fetchone())
        rows = db.execute(self._DISPATCH + " AND d.request_id=? ORDER BY d.seq", (account, rid))
        data["dispatches"] = [self._public_dispatch(db, account, row) for row in rows]
        data["status"] = "dispatched" if data["dispatches"] else "accepted"
        return data

    def request(self,account,rid):
        with self.tx() as db:
            return self.req(db,account,rid)

    def timeline(self,account,conversation_id,after=0,limit=100):
        with self.tx() as db:
            conv=self.conv(db,account,conversation_id)
            limit = max(1,min(500,int(limit)))
            rows = list(db.execute("""SELECT t.seq,r.id,r.role,r.text,r.request_id,r.dispatch_id,
                         r.conversation_id,r.created_at,r.kind FROM timeline_items t
                         JOIN records r ON (t.account,t.record_id)=(r.account,r.id)
                         WHERE t.account=? AND t.conversation_id=? AND t.seq>? ORDER BY t.seq LIMIT ?""",
                         (account,conversation_id,after,limit+1)))
            items = [dict(r) for r in rows[:limit]]
            # Fetch replies once per page. Only local results get a read location.
            # In particular a preview in the main inbox must never acknowledge a child.
            ids = list(dict.fromkeys(i["dispatch_id"] for i in items if i["role"] == "dispatch"))
            dispatches = {}
            if ids:
                sql = self._DISPATCH + " AND d.id IN (SELECT value FROM json_each(?))"
                for row in db.execute(sql, (account, json.dumps(ids))):
                    data = self._public_dispatch(db, account, row)
                    local = row["result_conversation"] == conversation_id
                    if data["result_id"] and conv["kind"] == "main" and not local:
                        data["result"] = data["result_preview"] = inbox.result_preview(data)
                        data.pop("topics", None)
                        data.pop("source_conversations", None)
                    dispatches[data["id"]] = (data, local)
            locations = []
            for item in items:
                if item["role"] != "dispatch":
                    locations.append((item, item["id"]))
                    continue
                pair = dispatches.get(item["dispatch_id"])
                if pair is None:
                    raise Error(404, "记录不存在")
                data, local = pair
                item["dispatch"] = data
                if local and data["result_id"]:
                    locations.append((item, data["result_id"]))
            index = self.result_locations(db, account, [sid for _, sid in locations])
            for item, sid in locations:
                item.update(index[sid])
            return {"items":items,"cursor":items[-1]["seq"] if items else after,"has_more":len(rows)>limit}

    def events(self,account,after=0,limit=100):
        with self.tx() as db:
            high = db.execute("SELECT coalesce(max(id),0) FROM events WHERE account=?",(account,)).fetchone()[0]
            if after>high:
                return {"events":[],"cursor":high,"reset":True}
            rows = [dict(r) for r in db.execute("""SELECT id,kind,request_id,conversation_id,dispatch_id,created_at
                     FROM events WHERE account=? AND id>? ORDER BY id LIMIT ?""",(account,after,max(1,min(limit,500))))]
            return {"events":rows,"cursor":rows[-1]["id"] if rows else after,"reset":False}

    def personal(self, account):
        return self.assistant is not None and account in self.assistant.accounts

    def privacy_epoch(self, db, account):
        if self.personal(account):
            from assistant.memory import epoch
            return epoch(db, account)
        return None

    def reusable(self, db, account, row):
        if not self.personal(account):
            return True
        from assistant.memory import forbidden
        if row["kind"]=="status" or forbidden(db, account, row["conversation_id"], row["id"], row["text"]):
            return False
        if row["dispatch_id"]:
            users = db.execute("""SELECT id,conversation_id,text FROM records
                WHERE account=? AND dispatch_id=? AND role='user' AND id<>?""",
                (account,row["dispatch_id"],row["id"]))
        elif row["role"]=="assistant":
            users = db.execute("""SELECT r.id,r.conversation_id,r.text FROM pa_answer_origin p
                JOIN records r ON r.account=p.account AND r.id=p.origin
                WHERE p.account=? AND p.answer=? AND p.revoked=0""",(account,row["id"])).fetchall()
            if not users:
                return False
        else:
            return True
        return not any(forbidden(db,account,u["conversation_id"],u["id"],u["text"]) for u in users)

    def evidence(self, db, account, cid, cutoff):
        rows = db.execute("""SELECT id,conversation_id,request_id,dispatch_id,role,text,created_at,kind
                          FROM records WHERE account=? AND conversation_id=? AND evidence=1 AND created_at<=?
                          ORDER BY created_at,rowid""",(account,cid,cutoff))
        for page in iter(lambda: rows.fetchmany(200),[]):
            for r in page:
                if self.reusable(db,account,r):
                    yield dict(r)

    def histories(self,account):
        with self.tx() as db:
            return [(r["conversation_id"],r["title"],json.loads(r["cursor"]) if r["cursor"] else None)
                    for r in db.execute("""SELECT h.*,c.title FROM history_cursors h JOIN conversations c
                              ON (h.account,h.conversation_id)=(c.account,c.id) WHERE h.account=?""",(account,))]

    def forget_history_row(self,db,account,cid,prev):
        db.execute("DELETE FROM history_rows WHERE account=? AND conversation_id=? AND raw_id=?",
                   (account,cid,prev["raw_id"]))
        if prev["imported"]:
            if self.assistant:
                self.assistant.invalidate(db,account,prev["source_id"])
            db.execute("DELETE FROM timeline_items WHERE account=? AND record_id=?",(account,prev["source_id"]))
            db.execute("DELETE FROM records WHERE account=? AND id=?",(account,prev["source_id"]))

    def _remap_compaction(self, db, account, cid, key, row, at):
        """Re-key native anchors, never the source IDs used by memory, approvals and inbox."""
        proof = row["lineage"]
        role, prior, receipt = proof["role"], proof["previous"], proof.get("submission_id")
        submission = row.get("submission_id") or receipt
        if (role != row["role"] or not prior or key in prior or receipt and receipt != submission):
            raise ValueError("压缩记录的提交凭据不一致")
        scope = (account, cid, json.dumps([key, *prior]))
        where = "account=? AND conversation_id=? AND raw_id IN (SELECT value FROM json_each(?))"
        mappings = db.execute("SELECT * FROM history_rows WHERE "+where, scope).fetchall()
        links = db.execute("SELECT * FROM inbox_native_links WHERE "+where, scope).fetchall()
        if len(mappings) > 1 or len(links) > 1:
            raise ValueError("压缩记录的原文定位不唯一")
        if links:
            linked = links[0]["submission_id"]
            if role != "assistant" or submission and submission != linked:
                raise ValueError("压缩答复与原回执冲突")
            submission = linked
            db.execute("UPDATE inbox_native_links SET raw_id=? WHERE "+where, (key, *scope))
        current = mappings[0] if mappings else None
        if current and current["source_id"]:
            origin = db.execute("""SELECT role,conversation_id FROM records
                WHERE account=? AND id=?""", (account, current["source_id"])).fetchone()
            if not origin or origin["role"] != role or origin["conversation_id"] != cid:
                raise ValueError("压缩记录与会话来源不符")
        if current and current["raw_id"] != key:
            db.execute("UPDATE history_rows SET raw_id=? WHERE "+where, (key, *scope))

        # A previous client may already have rebuilt the transcript, losing the
        # original mapping. Only a terminal native receipt + the scoped product
        # attempt can repair this. Never coalesce two turns by matching text.
        if receipt and (not current or current["imported"] or not current["source_id"]):
            canonical = db.execute("""
                SELECT r.id FROM attempts a JOIN dispatches d ON (a.account,a.dispatch_id)=(d.account,d.id)
                JOIN records r ON (r.account,r.conversation_id,r.dispatch_id)=(a.account,a.target_id,a.dispatch_id)
                WHERE a.account=? AND a.target_id=? AND a.id=? AND a.status='completed'
                  AND r.role=? AND r.kind!='history'
                  AND ((r.role='user' AND r.text=d.text AND a.text=?)
                    OR (r.role='assistant' AND r.id=a.result_id AND r.text=?))
                  AND NOT EXISTS(SELECT 1 FROM history_rows h WHERE h.account=r.account AND h.source_id=r.id)
                """, (account, cid, receipt, role, row["text"], row["text"])).fetchall()
            if len(canonical) == 1:
                if current and current["imported"]:
                    duplicate = db.execute("""SELECT 1 FROM records WHERE account=? AND conversation_id=?
                        AND id=? AND role='user' AND kind='history' AND dispatch_id IS NULL
                        AND text=? AND created_at=?""",
                        (account, cid, current["source_id"], row["text"], at)).fetchone()
                    if role != "user" or not duplicate:
                        raise ValueError("不能确定压缩历史副本的来源")
                    if (not self.assistant or account not in self.assistant.accounts) and db.execute(
                            "SELECT 1 FROM sqlite_master WHERE name='pa_input'").fetchone() and db.execute(
                            "SELECT 1 FROM pa_input WHERE account=? AND source=?",
                            (account, current["source_id"])).fetchone():
                        raise ValueError("需在已启用的个人助理中处理历史副本")
                    self.forget_history_row(db, account, cid, {**current, "raw_id": key})
                db.execute("INSERT OR REPLACE INTO history_rows VALUES(?,?,?,?,0)",
                           (account, cid, key, canonical[0][0]))
        return submission

    def apply_history(self,account,cid,rows,cursor,reset=False,final=True,update_cursor=True):
        """Atomically advance a cursor with its transcript projection. Raw IDs stay session-scoped."""
        personal = self.assistant and account in self.assistant.accounts
        with self.tx(True) as db:
            if reset:
                db.execute("INSERT OR IGNORE INTO rebuilding_history VALUES(?,?)",(account,cid))
                db.execute("DELETE FROM rebuilt_rows WHERE account=? AND conversation_id=?",(account,cid))
                db.execute("""UPDATE records SET evidence=0 WHERE account=? AND id IN (
                           SELECT source_id FROM history_rows WHERE account=? AND conversation_id=? AND imported=1)""",
                           (account,account,cid))
            rebuilding=db.execute("SELECT 1 FROM rebuilding_history WHERE account=? AND conversation_id=?",(account,cid)).fetchone()
            for row in rows:
                key=str(row["id"])
                if row["role"] not in ("assistant","user") or not inbox.readable_history(row):
                    continue
                if rebuilding:
                    db.execute("INSERT OR IGNORE INTO rebuilt_rows VALUES(?,?,?)",(account,cid,key))
                at=datetime.fromisoformat(str(row["created_at"]).replace("Z","+00:00"))
                if at.tzinfo is None:
                    raise ValueError("历史记录缺少时区")
                at=at.astimezone(timezone.utc).isoformat()
                submission=row.get("submission_id")
                if row.get("lineage"):
                    submission=self._remap_compaction(db,account,cid,key,row,at)
                existing=db.execute("""SELECT * FROM history_rows WHERE account=? AND conversation_id=? AND raw_id=?""",
                                    (account,cid,key)).fetchone()
                role=row["role"]
                text=row["text"]
                if role=="assistant" and not submission:
                    link=db.execute("SELECT submission_id FROM inbox_native_links WHERE account=? AND conversation_id=? AND raw_id=?",
                                    (account,cid,key)).fetchone()
                    submission=link[0] if link else None
                if row.get("awaiting_settlement") and role=="assistant" and not existing:
                    cutover=db.execute("SELECT at FROM inbox_cutover").fetchone()[0]
                    if at>=cutover:
                        # Gateway transcripts can already contain a stopped or
                        # still-running assistant's text. Its durable terminal
                        # receipt will project the one proved row independently.
                        continue
                if existing and existing["source_id"]:
                    old=self.source_in(db,account,existing["source_id"])
                    proven_origin = row.get("lineage") and not existing["imported"] and old["role"] == role
                    if not rebuilding or proven_origin or (old["role"]==role and old["text"]==text and
                                          (not existing["imported"] or old["created_at"]==at)):
                        if rebuilding and existing["imported"] and not (personal and role=="assistant"):
                            db.execute("UPDATE records SET evidence=1 WHERE account=? AND id=?",(account,old["id"]))
                        if personal and existing["imported"]:
                            self.assistant.native_history(db,account,cid,submission,old["id"],role)
                        if row.get("settled") and role=="assistant" and existing["imported"]:
                            inbox.register(db,account,cid,old["id"],row.get("returned_at") or at,native=True)
                        continue
                    self.forget_history_row(db,account,cid,existing)
                # Correlate by submission whenever possible. Legacy transcripts without an ID
                # may match one product origin per identical complete message in turn order.
                base="""SELECT r.id FROM records r WHERE r.account=? AND r.conversation_id=? AND r.role=?
                       AND r.dispatch_id IS NOT NULL AND r.evidence=1 AND r.text=?
                       AND NOT EXISTS (SELECT 1 FROM history_rows h WHERE h.account=r.account AND h.source_id=r.id)"""
                args=(account,cid,role,text)
                attempt=None
                if submission:
                    attempt=db.execute("SELECT * FROM attempts WHERE account=? AND target_id=? AND id=?",
                                       (account,cid,submission)).fetchone()
                expanded_input = False
                if role == "user" and not submission and MATERIALS_LABEL in text:
                    attempt = db.execute("""SELECT a.* FROM attempts a JOIN dispatches d
                        ON (a.account,a.dispatch_id)=(d.account,d.id) JOIN requests q
                        ON (q.account,q.id)=(d.account,d.request_id)
                        WHERE a.account=? AND a.target_id=? AND a.text=? AND a.text!=d.text
                        AND abs(julianday(q.created_at)-julianday(?))*86400<180
                        ORDER BY abs(julianday(q.created_at)-julianday(?)),a.seq LIMIT 1""",
                                         (account,cid,text,at,at)).fetchone()
                if attempt and role=="assistant":
                    db.execute("INSERT OR IGNORE INTO inbox_native_links VALUES(?,?,?,?)",(account,cid,submission,key))
                    match={"id":attempt["result_id"]} if attempt["result_id"] else None
                elif attempt:
                    if text == attempt["text"]:
                        original = db.execute("SELECT text FROM dispatches WHERE account=? AND id=?",
                                              (account,attempt["dispatch_id"])).fetchone()[0]
                        expanded_input = original != text
                        args = (account, cid, role, original)
                    match=db.execute(base+" AND r.dispatch_id=? ORDER BY r.rowid LIMIT 1",
                                     args+(attempt["dispatch_id"],)).fetchone()
                elif not submission:
                    match=db.execute(base+" AND abs(julianday(r.created_at)-julianday(?))*86400<180 "
                                     "ORDER BY abs(julianday(r.created_at)-julianday(?)),r.rowid LIMIT 1",args+(at,at)).fetchone()
                else:
                    match=None
                imported=False
                if not match and self.assistant and role=="user" and submission:
                    match=db.execute("""SELECT r.id FROM pa_native n JOIN records r ON
                        n.account=r.account AND n.sid=r.id WHERE n.account=? AND n.cid=? AND n.submission=? AND r.text=?""",
                        (account,cid,submission,text)).fetchone()
                    if match:
                        db.execute("UPDATE records SET evidence=1 WHERE account=? AND id=?",(account,match["id"]))
                        self.display(db,account,cid,match["id"])
                if match:
                    sid=match["id"]
                elif expanded_input or attempt and role=="assistant":
                    # A running call will publish its own canonical final answer.
                    sid=None
                else:
                    rid="history-"+uid()
                    db.execute("INSERT INTO requests VALUES(?,?,?,?,?,?,?)",
                               (account,rid,cid,text,'[]',"UTC",at))
                    eligible = not (personal and role=="assistant")
                    sid=self.record(db,account,cid,rid,None,role,text,at,eligible,kind="history")
                    if personal:
                        self.assistant.native_history(db,account,cid,submission,sid,role)
                    imported=True
                    self.event(db,account,"history",rid,cid)
                db.execute("INSERT OR REPLACE INTO history_rows VALUES(?,?,?,?,?)",(account,cid,key,sid,imported))
                if imported and role=="assistant":
                    inbox.register(db,account,cid,sid,row.get("returned_at") or at,native=True)
            if rebuilding and final and update_cursor:
                old=list(db.execute("""SELECT h.* FROM history_rows h WHERE h.account=? AND h.conversation_id=?
                                    AND NOT EXISTS (SELECT 1 FROM rebuilt_rows b WHERE (b.account,b.conversation_id,b.raw_id)
                                    =(h.account,h.conversation_id,h.raw_id))""",(account,cid)))
                for prev in old:
                    self.forget_history_row(db,account,cid,prev)
                db.execute("DELETE FROM rebuilding_history WHERE account=? AND conversation_id=?",(account,cid))
                db.execute("DELETE FROM rebuilt_rows WHERE account=? AND conversation_id=?",(account,cid))
                self.event(db,account,"history_reset",conversation_id=cid)
            if update_cursor:
                db.execute("UPDATE history_cursors SET cursor=? WHERE account=? AND conversation_id=?",
                           (json.dumps(cursor),account,cid))

    def review(self, account, cutoff, scope=None):
        evidence, missing = [], []
        with self.tx() as db:
            for c in db.execute("SELECT id,title FROM conversations WHERE account=?",(account,)):
                if scope is not None and c["id"] not in scope:
                    continue
                try:
                    evidence.extend(self.evidence(db,account,c["id"],cutoff))
                except (sqlite3.Error,OSError):
                    missing.append(c["title"]+" ("+c["id"]+")")
        return evidence, missing
