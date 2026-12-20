"""Account-scoped approvals and single-use dispatch for registered connectors."""
from contextlib import ExitStack
import json
from pathlib import Path
import time
from uuid import uuid4

from .contracts import SecurityError, canonical_json, fields, fingerprint, identifier, mail_proposal, page
from .ledger import Ledger, approval, audit
from .deliveries import GRAPH, REGISTERED, Deliveries, build_ticket, execution_id as delivery_id
from .mock_mail import MockMail, receipt_database
from .policy import APPROVED_SECONDS, PENDING_SECONDS, SUBMISSION_LEASE_SECONDS
from .policy import authority, require_device, require_send_authority


def _read_page(db, query, account, after, before, limit):
    """Existing consumers replay forwards. The inbox reads newest first without offsets."""
    if before is None:
        rows = db.execute(query + " AND sequence>? ORDER BY sequence LIMIT ?", (account,after,limit)).fetchall()
        return rows, rows[-1]["sequence"] if rows else after
    page(before, limit)
    if after:
        raise SecurityError(400, "只能指定一个分页方向")
    args = (account,)
    if before:
        query += " AND sequence<?"
        args += (before,)
    rows = db.execute(query + " ORDER BY sequence DESC LIMIT ?", args + (limit+1,)).fetchall()
    return rows[:limit], rows[limit-1]["sequence"] if len(rows)>limit else 0


def _recent_updates(db, account, cursor, limit):
    """Reconcile cached older cards from this account's bounded activity window."""
    events = db.execute("""SELECT sequence,action_id FROM audit WHERE account=?
        ORDER BY sequence DESC LIMIT ?""", (account,limit+1)).fetchall()
    # Global sequence numbers may have gaps between events for this account.
    result = {"updates": [], "updates_since": events[limit]["sequence"] if len(events)>limit else 0,
              "revision": events[0]["sequence"] if events else 0}
    ids = {event["action_id"] for event in events[:limit] if event["action_id"]}
    if cursor and ids:
        keys = ",".join("?" for _ in ids)
        rows = db.execute(f"""SELECT * FROM approvals WHERE account=? AND sequence<?
            AND status!='pending' AND id IN ({keys}) ORDER BY sequence DESC""", (account,cursor,*ids))
        result["updates"] = [_view(db,row,detail=False) for row in rows]
    return result


def _view(db, row, detail=True):
    intent = json.loads(row["intent"])
    intent.pop("source_item_fingerprint", None)
    intent.pop("credential_ref", None)
    intent.pop("excerpt", None)
    if not detail:
        intent.pop("body")
        intent.pop("source_item_title", None)
    reason = None
    if row["status"] == "invalidated":
        event = db.execute("SELECT reason FROM audit WHERE account=? AND action_id=? AND kind='invalidated' "
                           "ORDER BY sequence DESC LIMIT 1", (row["account"], row["id"])).fetchone()
        reason = event["reason"] if event else None
        if reason == "source_changed":
            intent.pop("source_item_title", None)
    return dict(intent, id=row["id"], intent_hash=row["intent_hash"], status=row["status"], invalidation_reason=reason,
                expires_at=row["expires_at"], approval_expires_at=row["approval_expires_at"],
                receipt=row["receipt"], execution_id=row["execution_id"])


def _retry(db, account, device, operation, digest):
    if operation is None:
        return None
    old = db.execute("SELECT fingerprint,result FROM operations WHERE account=? AND device=? AND id=?",
                     (account, device, operation)).fetchone()
    if old is None:
        return None
    if old["fingerprint"] != digest:
        raise SecurityError(409, "此操作编号已用于另一请求")
    return json.loads(old["result"])


def _remember(db, account, device, operation, digest, result):
    if operation is not None:
        db.execute("INSERT INTO operations VALUES(?,?,?,?,?)",
                   (account, device, operation, digest, canonical_json(result)))


def _invalidate(db, account, selector, args, now, reason, device=None):
    rows = db.execute("SELECT id FROM approvals WHERE account=? AND status IN ('pending','approved') "
                      "AND (" + selector + ")", (account, *args)).fetchall()
    for row in rows:
        db.execute("UPDATE approvals SET status='invalidated' WHERE id=?", (row["id"],))
        audit(db, account, "invalidated", now, action_id=row["id"], device=device, reason=reason)
    return len(rows)


class SecurityService:
    def __init__(self, database: Path, clock=time.time, *, connector=None, source_guard=None, tools=False, deliveries=None, detector=None):
        database = Path(database)
        self._ledger = Ledger(database)
        self._clock = clock
        self._source_guard = source_guard
        self._connector = connector if connector is not None else MockMail(receipt_database(database))
        self.deliveries=Deliveries(deliveries,detector,clock) if deliveries and tools else None
        self.tools = None
        if tools:
            from .tool_jobs import Work
            self.tools = Work(self._ledger, clock, executors=tools if isinstance(tools, dict) else None, detector=detector)

    def workspace_tool(self, operation, account, *args):
        """Authenticated product endpoint. Agent calls have a distinct socket."""
        if self.tools is None or operation not in ("upload","library","retain","outputs","part","prepare","start","finish","summaries","capabilities"):
            raise SecurityError(403, "未启用工作区工具")
        result=getattr(self.tools, operation)(account, *args)
        if self.deliveries and operation=="capabilities":
            result["deliveries"]=self.deliveries.choices(account)
        return result

    def register_device(self, account, device):
        identifier(device, "设备编号")
        with self._ledger.connect(write=True) as db:
            db.execute("INSERT OR IGNORE INTO authority(account) VALUES(?)", (account,))
            db.execute("INSERT OR IGNORE INTO devices(account,device) VALUES(?,?)", (account, device))
            return bool(db.execute("SELECT active FROM devices WHERE account=? AND device=?",
                                   (account, device)).fetchone()[0])

    def device_active(self, account, device):
        with self._ledger.connect() as db:
            return db.execute("SELECT 1 FROM devices WHERE account=? AND device=? AND active=1",
                              (account, device)).fetchone() is not None

    def paused(self, account):
        with self._ledger.connect() as db:
            state = db.execute("SELECT paused FROM authority WHERE account=?", (account,)).fetchone()
            return bool(state and state["paused"])

    def device_state(self, account, device):
        with self._ledger.connect() as db:
            require_device(db, account, device)
            state = db.execute("SELECT paused,connector_enabled FROM authority WHERE account=?", (account,)).fetchone()
            pending = db.execute("SELECT count(*) FROM approvals WHERE account=? AND status='pending' AND expires_at>?",
                                 (account, self._clock())).fetchone()[0]
            devices = db.execute("SELECT device,active FROM devices WHERE account=? ORDER BY device", (account,))
            result={"enabled": True, "device_id": device, "paused": bool(state["paused"]),
                    "connector_enabled": bool(state["connector_enabled"]), "pending_count": pending,
                    "devices": [{"id": row["device"], "active": bool(row["active"])} for row in devices]}

        if self.deliveries:
            result["report_connectors"]=True
        if self.deliveries and GRAPH in self.deliveries.adapters:
            try:
                status=self.deliveries.adapters[GRAPH].public(account)
                result["outlook"]={k:status.get(k) for k in ("linked","address","can_send","consumed")}
            except (SecurityError,OSError,TimeoutError):
                result["outlook"]={"offline":True}
        return result

    def _expire(self, db, account, now):
        return _invalidate(db, account, "(status='pending' AND expires_at<=?) OR (status='approved' AND approval_expires_at<=?)",
                           (now, now), now, "expired")

    def _source_reader(self, stack):
        lookup = None

        def resolve(account, item_id):
            nonlocal lookup
            if self._source_guard is None:
                raise SecurityError(503, "关联事项暂无法核验")
            if lookup is None:
                lookup = stack.enter_context(self._source_guard.acquire())
            return lookup(account, item_id)

        return resolve

    def _refresh_source(self, db, row, resolve, now, *, require_available=False):
        if row["status"] not in {"pending", "approved"}:
            return True
        intent = json.loads(row["intent"])
        item_id = intent.get("source_item_id")
        if item_id is None:
            return True
        try:
            source = resolve(row["account"], item_id)
        except SecurityError as exc:
            if exc.status == 503 and not require_available:
                return False
            if exc.status != 409:
                raise
            source = None
        if (source is not None and source["revision"] == intent["source_item_revision"]
                and source["fingerprint"] == intent["source_item_fingerprint"]):
            return True
        _invalidate(db, row["account"], "id=?", (row["id"],), now, "source_changed")
        return False

    def _task_version(self, db, account, device, requested, now):
        replaced_id = requested.get("replace_id")
        if replaced_id is None:
            task_id = requested.get("task_id") or uuid4().hex
            if db.execute("SELECT 1 FROM approvals WHERE account=? AND task_id=?", (account, task_id)).fetchone():
                raise SecurityError(409, "已有任务需要按当前版本修改")
            return task_id, requested.get("task_revision", 1), requested.get("task_expires_at")

        previous = approval(db, account, replaced_id)
        newer = db.execute("SELECT 1 FROM approvals WHERE account=? AND task_id=? AND task_revision>?",
                           (account, previous["task_id"], previous["task_revision"])).fetchone()
        if json.loads(previous["intent"]).get("connector")!="mock_mail":
            raise SecurityError(409,"已绑定报告的操作不能改为模拟邮件")
        if newer or previous["status"] in {"submitted", "completed", "unknown","accepted"}:
            raise SecurityError(409, "旧版本已经更换或进入执行")
        revision = previous["task_revision"] + 1
        if (requested.get("task_id", previous["task_id"]) != previous["task_id"]
                or requested.get("task_revision", revision) != revision):
            raise SecurityError(409, "任务版本已更换")
        _invalidate(db, account, "id=?", (replaced_id,), now, "replaced", device)
        previous_deadline = json.loads(previous["intent"]).get("task_expires_at")
        deadlines = [value for value in (previous_deadline, requested.get("task_expires_at")) if value is not None]
        return previous["task_id"], revision, min(deadlines) if deadlines else None

    def _propose_report(self, account, device, body):
        if not self.deliveries:
            raise SecurityError(403,"报告外发未启用")
        operation=identifier(body.get("operation_id"),"操作编号")
        digest=fingerprint(["report-proposal",body])
        with self._ledger.connect(write=True) as db:
            require_device(db,account,device)
            now=self._clock()
            self._expire(db,account,now)
            old=_retry(db,account,device,operation,digest)
            if old is not None:
                return _view(db,approval(db,account,old))
            require_send_authority(db,account)
            expires=now+PENDING_SECONDS
            intent=self.deliveries.make(db,account,device,body,expires)
            action=uuid4().hex
            db.execute("INSERT INTO approvals(id,account,proposer,task_id,task_revision,intent,intent_hash,status,expires_at) "
                       "VALUES(?,?,?,?,1,?,?,'pending',?)",
                       (action,account,device,intent["task_id"],canonical_json(intent),fingerprint(intent),expires))
            audit(db,account,"proposed",now,device=device,action_id=action,reason=intent["connector"])
            _remember(db,account,device,operation,digest,action)
            return _view(db,approval(db,account,action))

    def propose(self, account, device, body):
        if isinstance(body,dict) and body.get("connector") in REGISTERED:
            return self._propose_report(account,device,body)
        requested = mail_proposal(body)
        operation = requested.pop("operation_id", None)
        digest = fingerprint(["proposal", requested])
        with ExitStack() as stack, self._ledger.connect(write=True) as db:
            require_device(db, account, device)
            now = self._clock()
            self._expire(db, account, now)
            resolve = self._source_reader(stack)
            old = _retry(db, account, device, operation, digest)
            if old is not None:
                self._refresh_source(db, approval(db, account, old), resolve, now)
                return _view(db, approval(db, account, old))
            require_send_authority(db, account)
            task, revision, task_deadline = self._task_version(db, account, device, requested, now)
            intent = {key: requested[key] for key in ("recipient", "subject", "body", "attachments", "purpose")}
            intent.update(sender_account=account, connector="mock_mail", task_id=task, task_revision=revision)
            item_id = requested.get("source_item_id")
            if "replace_id" in requested:
                previous = json.loads(approval(db, account, requested["replace_id"])["intent"])
                previous_source = previous.get("source_item_id")
                if item_id is not None and previous_source != item_id:
                    raise SecurityError(409, "更改关联事项需要新建草稿")
                item_id = previous_source
            if item_id is not None:
                source = resolve(account, item_id)
                intent.update(source_item_id=item_id, source_item_title=source["title"],
                              source_item_revision=source["revision"], source_item_fingerprint=source["fingerprint"])
                if source["expires_at"] is not None:
                    task_deadline = min(task_deadline, source["expires_at"]) if task_deadline is not None else source["expires_at"]
            expires = min(now + PENDING_SECONDS, task_deadline) if task_deadline is not None else now + PENDING_SECONDS
            if expires <= now:
                raise SecurityError(409, "任务已过期")
            # A previously reviewed approval cannot extend its source task's authority.
            if task_deadline is not None:
                intent["task_expires_at"] = task_deadline
            action_id = uuid4().hex
            db.execute("INSERT INTO approvals(id,account,proposer,task_id,task_revision,intent,intent_hash,status,expires_at) "
                       "VALUES(?,?,?,?,?,?,?,'pending',?)",
                       (action_id, account, device, task, revision, canonical_json(intent), fingerprint(intent), expires))
            audit(db, account, "proposed", now, device=device, action_id=action_id)
            _remember(db, account, device, operation, digest, action_id)
            return _view(db, approval(db, account, action_id))

    def list_approvals(self, account, after=0, limit=100, *, device=None, read_only=False, before=None):
        if type(limit) is int and 1 <= limit <= 500:
            limit = min(limit, 100)
        page(after, limit)
        with ExitStack() as stack, self._ledger.connect(write=not read_only) as db:
            if device is not None:
                require_device(db, account, device)
            now = self._clock()
            if not read_only:
                self._expire(db, account, now)
            rows,cursor = _read_page(db, "SELECT * FROM approvals WHERE account=?", account, after, before, limit)
            # An old pending proposal must remain reachable even after a burst of newer decisions.
            pending = []
            if before == 0 and cursor:
                pending = db.execute("""SELECT * FROM approvals WHERE account=? AND sequence<?
                    AND status='pending' AND expires_at>? ORDER BY sequence DESC LIMIT ?""",
                    (account,cursor,now,limit)).fetchall()
            if not read_only:
                resolve = self._source_reader(stack)
                def refresh(row):
                    return row if self._refresh_source(db,row,resolve,now) else approval(db,account,row["id"])
                rows = [refresh(row) for row in rows]
                pending = [refresh(row) for row in pending]
            result = {"approvals": [_view(db,row,detail=False) for row in rows], "cursor": cursor}
            if before == 0:
                result["pending"] = [_view(db,row,detail=False) for row in pending if row["status"]=="pending"]
                result.update(_recent_updates(db,account,cursor,limit))
                result["pending_count"] = db.execute("""SELECT count(*) FROM approvals
                    WHERE account=? AND status='pending' AND expires_at>?""",(account,now)).fetchone()[0]
            return result

    def approval(self, account, action_id, *, device=None, read_only=False):
        with ExitStack() as stack, self._ledger.connect(write=not read_only) as db:
            if device is not None:
                require_device(db, account, device)
            now = self._clock()
            if not read_only:
                self._expire(db, account, now)
                self._refresh_source(db, approval(db, account, action_id), self._source_reader(stack), now)
            return _view(db, approval(db, account, action_id))

    def decide(self, account, device, action_id, body):
        fields(body, ("decision", "intent_hash", "operation_id","confirm_connector"))
        decision = body.get("decision")
        intent_hash = body.get("intent_hash")
        operation = identifier(body.get("operation_id"), "操作编号")
        if decision not in ("approve", "reject") or not isinstance(intent_hash, str):
            raise SecurityError(400, "审批参数无效")
        confirmed=body.get("confirm_connector")
        digest = fingerprint(["decision", action_id, decision, intent_hash]+([confirmed] if confirmed else []))
        with ExitStack() as stack, self._ledger.connect(write=True) as db:
            require_device(db, account, device)
            now = self._clock()
            self._expire(db, account, now)
            resolve = self._source_reader(stack)
            old = _retry(db, account, device, operation, digest)
            if old is not None:
                self._refresh_source(db, approval(db, account, old), resolve, now)
                return _view(db, approval(db, account, old))
            row = approval(db, account, action_id)
            if row["intent_hash"] != intent_hash:
                raise SecurityError(409, "审批内容版本不一致")
            state = "approved" if decision == "approve" else "rejected"
            if (row["status"] == "pending" and state == "approved"
                    and not self._refresh_source(db, row, resolve, now, require_available=True)):
                _remember(db, account, device, operation, digest, action_id)
                return _view(db, approval(db, account, action_id))
            if row["status"] == "pending":
                if state == "approved":
                    require_send_authority(db, account)
                    intent=json.loads(row["intent"])
                    if fingerprint(intent)!=intent_hash:
                        raise SecurityError(409,"审批内容已变更")
                    if intent["connector"]!="mock_mail":
                        if not self.deliveries or confirmed!=intent["connector"]:
                            raise SecurityError(409,"请在新版客户端核对真实目标后批准")
                        self.deliveries.verify(db,account,intent)
                    elif confirmed:
                        raise SecurityError(409,"审批类型不匹配")
                    deadline = now + APPROVED_SECONDS
                    task_deadline = json.loads(row["intent"]).get("task_expires_at")
                    if task_deadline is not None:
                        deadline = min(deadline, task_deadline)
                else:
                    deadline = None
                db.execute("UPDATE approvals SET status=?,reviewer=?,approval_expires_at=? WHERE id=?",
                           (state, device, deadline, action_id))
                audit(db, account, state, now, device=device, action_id=action_id)
            elif row["status"] != state and not (state == "approved" and row["execution_id"]):
                raise SecurityError(409, "审批已经处理或失效")
            _remember(db, account, device, operation, digest, action_id)
            return _view(db, approval(db, account, action_id))

    def _outlook_control(self, account, device, action, operation):
        if not self.deliveries or GRAPH not in self.deliveries.adapters:
            raise SecurityError(403,"测试邮箱未启用")
        adapter=self.deliveries.adapters[GRAPH]
        digest=fingerprint(["outlook",action])
        with self._ledger.connect(write=True) as db:
            require_device(db,account,device)
            if action=="link_outlook":
                # Never persist a sign-in URL, nonce or code in the audit database.
                require_send_authority(db,account)
                result=adapter.begin(account,device)
                audit(db,account,action,self._clock(),device=device)
                return result
            old=_retry(db,account,device,operation,digest)
            if old is not None:
                return old
            adapter.revoke(account)
            count=_invalidate(db,account,"json_extract(intent,'$.connector')=?",(GRAPH,),
                              self._clock(),"connector_revoked",device)
            result={"action":action,"linked":False,"invalidated":count}
            audit(db,account,action,self._clock(),device=device)
            _remember(db,account,device,operation,digest,result)
            return result

    def controls(self, account, device, body):
        fields(body, ("action", "target_id", "operation_id"))
        action = body.get("action")
        target = body.get("target_id")
        operation = identifier(body.get("operation_id"), "操作编号")
        if action in ("link_outlook","unlink_outlook") and target is None:
            return self._outlook_control(account,device,action,operation)
        if action in ("revoke_device", "cancel"):
            target = identifier(target)
        elif action in ("pause", "resume", "revoke_connector"):
            if target is not None and (action != "revoke_connector" or target != "mock_mail"):
                raise SecurityError(400, "控制目标无效")
        else:
            raise SecurityError(400, "控制操作无效")
        digest = fingerprint(["control", action, target])
        with self._ledger.connect(write=True) as db:
            require_device(db, account, device)
            old = _retry(db, account, device, operation, digest)
            if old is not None:
                return old
            now = self._clock()
            count = 0
            if action in ("pause", "resume"):
                db.execute("UPDATE authority SET paused=? WHERE account=?", (action == "pause", account))
                if action == "pause":
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tool_jobs'").fetchone():
                        db.execute("UPDATE tool_jobs SET status='revoked' WHERE account=? AND status IN ('ready','active')",
                                   (account,))
                    count = _invalidate(db, account, "1", (), now, "paused", device)
            elif action == "revoke_connector":
                db.execute("UPDATE authority SET connector_enabled=0 WHERE account=?", (account,))
                count = _invalidate(db, account, "1", (), now, "connector_revoked", device)
            elif action == "revoke_device":
                exists = db.execute("UPDATE devices SET active=0 WHERE account=? AND device=?", (account, target))
                if not exists.rowcount:
                    raise SecurityError(404, "设备不存在")
                count = _invalidate(db, account, "proposer=? OR reviewer=?", (target, target), now,
                                    "device_revoked", device)
            else:
                row = approval(db, account, target)
                if row["execution_id"] is not None:
                    raise SecurityError(409, "动作已进入外部执行，请核对执行结果")
                count = _invalidate(db, account, "id=?", (target,), now, "cancelled", device)
            audit(db, account, action, now, device=device, action_id=target if action == "cancel" else None)
            state = authority(db, account)
            result = {"action": action, "paused": bool(state["paused"]),
                      "connector_enabled": bool(state["connector_enabled"]), "invalidated": count}
            _remember(db, account, device, operation, digest, result)
            return result

    def activity(self, account, after=0, limit=100, *, device=None, before=None):
        if type(limit) is int and 1 <= limit <= 500:
            limit = min(limit, 100)
        page(after, limit)
        with self._ledger.connect() as db:
            if device is not None:
                require_device(db, account, device)
            rows,cursor = _read_page(db, "SELECT sequence,device,kind,action_id,execution_id,at,reason "
                                     "FROM audit WHERE account=?", account, after, before, limit)
            return {"events": [dict(row) for row in rows], "cursor": cursor}

    def _claim(self):
        with ExitStack() as stack, self._ledger.connect(write=True) as db:
            rows = db.execute("SELECT * FROM approvals WHERE status='approved' ORDER BY sequence LIMIT 100").fetchall()
            resolve = self._source_reader(stack)
            for row in rows:
                account, action_id = row["account"], row["id"]
                now = self._clock()
                if row["approval_expires_at"] <= now:
                    _invalidate(db, account, "id=?", (action_id,), now, "expired")
                    continue
                try:
                    require_send_authority(db, account)
                    require_device(db, account, row["proposer"])
                    require_device(db, account, row["reviewer"])
                except SecurityError:
                    _invalidate(db, account, "id=?", (action_id,), now, "authority_changed")
                    continue
                intent = json.loads(row["intent"])
                if (fingerprint(intent) != row["intent_hash"] or intent["sender_account"] != account
                        or intent.get("connector") not in ("mock_mail",*REGISTERED)):
                    _invalidate(db, account, "id=?", (action_id,), now, "invalid_intent")
                    continue
                if not self._refresh_source(db, row, resolve, now):
                    continue
                now = self._clock()
                if row["approval_expires_at"] <= now:
                    _invalidate(db, account, "id=?", (action_id,), now, "expired")
                    continue
                external=intent["connector"]!="mock_mail"
                if external:
                    try:
                        if not self.deliveries:
                            raise SecurityError(403,"连接器未启用")
                        attachment=self.deliveries.verify(db,account,intent)
                    except (SecurityError,OSError,TimeoutError):
                        _invalidate(db,account,"id=?",(action_id,),now,"delivery_changed")
                        continue
                    now=self._clock()
                    if row["approval_expires_at"]<=now:
                        _invalidate(db,account,"id=?",(action_id,),now,"expired")
                        continue
                execution_id = delivery_id(account,action_id,intent["connector"]) if external else fingerprint(["mock-mail", account, action_id])
                db.execute("UPDATE approvals SET status='submitted',execution_id=?,submitted_at=? WHERE id=?",
                           (execution_id, now, action_id))
                audit(db, account, "submitted", now, action_id=action_id, execution_id=execution_id)
                return execution_id, intent, (build_ticket(row,intent),attachment) if external else None
        return None

    def _finish(self, execution, receipt):
        if receipt is not None:
            try:
                identifier(receipt, "回执编号")
            except SecurityError:
                receipt = None
        state = "completed" if receipt else "unknown"
        with self._ledger.connect(write=True) as db:
            row = db.execute("SELECT id,account,status,intent FROM approvals WHERE execution_id=?", (execution,)).fetchone()
            connector=json.loads(row["intent"])["connector"]
            if connector!="mock_mail":
                state=("accepted" if connector==GRAPH else "completed") if receipt==execution else "unknown"
                if state=="unknown":
                    receipt=None
            if row["status"] in ("submitted", "unknown") and row["status"] != state:
                db.execute("UPDATE approvals SET status=?,receipt=? WHERE execution_id=?", (state, receipt, execution))
                audit(db, row["account"], state, self._clock(), action_id=row["id"], execution_id=execution)
                return True
        return False

    def _reconcile(self):
        with self._ledger.connect() as db:
            rows = db.execute("SELECT sequence,execution_id,status,intent FROM approvals WHERE (status='unknown' OR "
                              "(status='submitted' AND submitted_at<=?)) AND sequence>? ORDER BY sequence LIMIT 25",
                              (self._clock() - SUBMISSION_LEASE_SECONDS, getattr(self, "_receipt_cursor", 0))).fetchall()
        self._receipt_cursor = rows[-1]["sequence"] if rows else 0
        changed = False
        for row in rows:
            try:
                key=json.loads(row["intent"])["connector"]
                adapter=self._connector if key=="mock_mail" else self.deliveries.adapters[key]
                receipt = adapter.receipt(row["execution_id"])
            except Exception:
                receipt = None
            changed |= self._finish(row["execution_id"], receipt)
        return changed

    def run_once(self):
        changed = self._reconcile()
        claimed = self._claim()
        if claimed is None:
            return changed
        execution, intent, payload = claimed
        try:
            if payload is None:
                receipt = self._connector.submit(execution, intent)
            else:
                receipt = self.deliveries.adapters[intent["connector"]].submit(execution,*payload)
        except Exception:
            # The external result may already exist. Reconcile using the same
            # execution ID. A transport failure must never trigger a resend.
            receipt = None
        self._finish(execution, receipt)
        return True
