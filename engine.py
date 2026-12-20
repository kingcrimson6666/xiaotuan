"""Durable routing and bounded, conversation-ordered Hermes work coordination."""
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone as utc_zone

from store import Error, require, uid, valid_text
from special_sessions import PURPOSE, destination
from security.model_failure import ModelRejection, TURN_NOTICES
from security.materials import request_materials, validate_materials, worker_prompt, tool_job


DEFAULT_WORKERS = 2


class Engine:
    def __init__(self,store,backend,workers=DEFAULT_WORKERS,router=None,summarizer=None,clock=None,inline_routing=False):
        self.store = store
        self.backend = backend
        self.workers = max(1,int(workers))
        if router is None:
            from intelligence import route
            router = route
        self.router = router
        self.summarizer = summarizer
        self.inline_routing = inline_routing
        self.route_lock = threading.Lock()
        self.route_wake = threading.Event()
        self.history_lock = threading.Lock()
        self.history_pages = 250
        self.clock = clock or (lambda: datetime.now(utc_zone.utc))
        self.threads = []
        self.wake = threading.Event()
        self.closing = threading.Event()
        self.lockfile = None

    def now(self):
        return self.clock().astimezone(utc_zone.utc)

    def native_bindings(self,account,ensure_children=False):
        provision=getattr(self.backend,"provision_children",None)
        if ensure_children and provision:
            provision(self.store,account)
        refresh=getattr(self.backend,"native_bindings",None)
        return refresh(self.store,account) if refresh else {}

    def ensure_native(self,account,cid):
        create=getattr(self.backend,"open_child",None)
        if create:
            create(self.store,account,cid)

    def candidates(self, db, account):
        personal = self.store.personal(account)
        if personal:
            from assistant import provenance
            disabled, masked = provenance.routing_filters(db,account)
        candidates = []
        for row in db.execute("""
            SELECT c.* FROM conversations c WHERE account=? AND kind='child' AND NOT EXISTS
            (SELECT 1 FROM special_sessions s WHERE (s.account,s.conversation_id)=(c.account,c.id))
            AND NOT EXISTS (SELECT 1 FROM inbox_native_unavailable u WHERE (u.account,u.conversation_id)=(c.account,c.id))
            ORDER BY updated_at DESC,id""",(account,)):
            candidate = dict(row)
            candidate.pop("account")
            candidate.update(archived=bool(candidate["archived"]), purpose=None)
            if personal:
                if row["id"] in disabled:
                    continue
                # The directory preview is denormalized and has no source ID.
                # Only verified excerpts and earlier user inputs can replace it.
                candidate["summary"] = ""
                candidate["title"] = provenance.safe_title(row["id"],row["title"],masked)
            candidates.append(candidate)
        return candidates

    def route_candidates(self, db, request):
        candidates = self.candidates(db, request["account"])
        by_id = {c["id"]: c for c in candidates}
        from intelligence import evidence_snippets
        for cid, excerpt in evidence_snippets(db, request["account"], request["text"],
                                              reusable=self.store.reusable).items():
            if cid in by_id:
                by_id[cid]["matched_evidence"] = excerpt
        # A reply can refer to an admitted task before the worker produces any
        # output. Use prior main-window inputs, never a later manual submission.
        rows = db.execute("""
            SELECT d.target_id,m.id,m.conversation_id,m.text,m.kind,m.role,m.dispatch_id FROM dispatches d
            JOIN requests r ON (r.account,r.id)=(d.account,d.request_id)
            JOIN requests current ON current.account=r.account AND current.id=?
            JOIN records m ON m.rowid=(SELECT rowid FROM records WHERE account=d.account
                AND dispatch_id=d.id AND role='user' AND evidence=1 ORDER BY rowid LIMIT 1)
            WHERE r.account=? AND r.entry_id=current.entry_id AND r.rowid<current.rowid
              AND julianday(r.created_at)>=julianday(current.created_at)-1.0/24
              AND d.target_id IS NOT NULL
              AND d.status IN ('queued','running','completed')
            ORDER BY r.rowid DESC,d.seq DESC LIMIT 24""",(request["id"],request["account"]))
        for row in rows:
            candidate = by_id.get(row["target_id"])
            if candidate is not None and self.store.reusable(db,request["account"],row):
                candidate.setdefault("recent_inputs", []).append(row["text"][:320])
                if not candidate["summary"]:
                    candidate["summary"] = row["text"][:180]
        return candidates

    def target(self, db, account, cid):
        row = self.store.conv(db,account,cid,active=True)
        if row["kind"]=="main":
            raise Error(400,"请选择二级会话")
        return cid

    def existing(self,db,account,rid,params):
        old = db.execute("SELECT params FROM requests WHERE account=? AND id=?",(account,rid)).fetchone()
        if old and old["params"]!=params:
            raise Error(409,"同一请求编号已用于其他内容")
        return self.store.req(db,account,rid) if old else None

    def submit(self, account, client_request_id, entry_id, text, target_id=None, reply_to=None, timezone="UTC",
               materials=None, work_id=None):
        rid = valid_text(client_request_id,"请求编号",256)
        valid_text(text)
        valid_text(entry_id,"入口",256)
        if target_id is not None:
            valid_text(target_id,"会话编号",256)
        if reply_to is not None:
            valid_text(reply_to,"来源编号",256)
        timezone = valid_text(timezone or "UTC","时区",128)
        materials = validate_materials(materials)
        if materials:
            valid_text(worker_prompt(text, materials))
        args = [entry_id, text, target_id, reply_to, timezone]
        if materials or work_id:
            args.append(materials)
        if work_id:
            args.append(work_id)
        params = json.dumps(args, ensure_ascii=False, sort_keys=True)
        with self.store.tx() as db:
            previous=self.existing(db,account,rid,params)
            # Automatic requests refresh the directory in the routing thread.
            # Explicit destinations need a current visibility check at admission.
            check_native_target = previous is None and (
                target_id is not None or reply_to is not None or
                self.store.conv(db,account,entry_id)["kind"]=="child"
            )
        if previous and (previous["dispatches"] or not self.inline_routing):
            return previous
        if check_native_target:
            self.native_bindings(account)
        with self.store.tx(True) as db:
            previous = self.existing(db,account,rid,params)
            if not previous:
                entry = self.store.conv(db,account,entry_id,active=True)
                selected = self.explicit(db,account,entry,target_id,reply_to)
                at = self.now().isoformat()
                db.execute("INSERT INTO requests VALUES(?,?,?,?,?,?,?)",(account,rid,entry_id,text,params,timezone,at))
                self.store.record(db,account,entry_id,rid,None,"user",text,at)
                self.store.event(db,account,"accepted",rid,entry_id)
                if selected:
                    plan=[{"action":"existing","text":text,"target":selected}]
                    self.apply_plan(db,account,rid,entry,plan,at)
                else:
                    db.execute("INSERT INTO routing_jobs(account,request_id) VALUES(?,?)",(account,rid))
            result = self.store.req(db,account,rid)
        self.wake.set()
        self.route_wake.set()
        if self.inline_routing and not result["dispatches"]:
            while self.route_next():
                if self.store.request(account,rid)["dispatches"]:
                    break
            return self.store.request(account,rid)
        return result

    def route_next(self):
        from intelligence import summary_scope
        with self.route_lock:
            with self.store.tx() as db:
                row=db.execute("""SELECT r.* FROM routing_jobs j JOIN requests r ON
                               (r.account,r.id)=(j.account,j.request_id) ORDER BY j.seq LIMIT 1""").fetchone()
                if not row:
                    return False
                account,rid,text=row["account"],row["id"],row["text"]
            plan_epoch = None
            rejected = None
            try:
                self.native_bindings(account)
                with self.store.tx() as db:
                    plan_epoch = self.store.privacy_epoch(db,account)
                    candidates=self.route_candidates(db,row)
                    scope=summary_scope(text,candidates)
                materials = request_materials(row["params"])
                if tool_job(row["params"]):
                    # A single selection authorizes a single task. Do not fan a private file out.
                    selected = self.validate_plan(self.router(text,candidates), text, [c["id"] for c in candidates])
                    plan = selected if (len(selected) == 1 and selected[0]["action"] in ("new","existing")) else [
                        {"action":"new","title":text.strip()[:36],"text":text}]
                elif materials and (scope["ids"] is not None or scope["needs_choice"]):
                    plan = [{"action": "direct", "text": text}]
                elif scope["ids"] is not None or scope["needs_choice"]:
                    plan=[{"action":"summary","text":text}]
                else:
                    plan=self.router(text,candidates)
            except ModelRejection as exc:
                rejected, plan = exc, None
            except Exception:
                plan=None
            with self.store.tx(True) as db:
                if not db.execute("SELECT 1 FROM routing_jobs WHERE account=? AND request_id=?",(account,rid)).fetchone():
                    return True
                entry=self.store.conv(db,account,row["entry_id"])
                options=[c["id"] for c in self.candidates(db,account)]
                if plan_epoch is not None and plan_epoch != self.store.privacy_epoch(db,account):
                    plan = None
                # A rejected router call has neither a child nor a worker submission.
                # Keep a single stable timeline row across explicit routing retries.
                pending=db.execute("""SELECT id FROM dispatches WHERE account=? AND request_id=?
                    AND status='queued' AND target_id IS NULL AND submission_id IS NULL
                    AND action='clarify'""",(account,rid)).fetchone()
                reuse=pending["id"] if pending else None
                if rejected is not None:
                    did=reuse or uid()
                    if not reuse:
                        db.execute("""INSERT INTO dispatches(account,id,request_id,text,action,status,error)
                            VALUES(?,?,?,?,'clarify','failed',?)""",(account,did,rid,text,str(rejected)))
                        self.store.record(db,account,entry["id"],rid,did,"dispatch",text,row["created_at"])
                    else:
                        db.execute("""UPDATE dispatches SET status='failed',error=?,version=version+1
                            WHERE account=? AND id=?""",(str(rejected),account,did))
                    self.store.event(db,account,"failed",rid,entry["id"],did)
                else:
                    plan=self.validate_plan(plan,text,options)
                    self.apply_plan(db,account,rid,entry,plan,row["created_at"],reuse=reuse)
                db.execute("DELETE FROM routing_jobs WHERE account=? AND request_id=?",(account,rid))
            self.wake.set()
            return True

    def apply_plan(self,db,account,rid,entry,plan,at,*,reuse=None):
        for part in plan:
            did,action,body = reuse or uid(),part["action"],part["text"]
            target = None
            if action in PURPOSE:
                target = destination(self.store,db,account,action)
            elif action=="new":
                target = self.store.new_conv(db,account,part.get("title") or body.strip()[:36],entry["main_id"])["id"]
            elif action=="existing":
                target=part["target"]
            wait_for_restore = target is not None and self.store.conv(db,account,target)["archived"]
            choices=[target] if wait_for_restore else (part.get("candidates") if action=="clarify" else [])
            if wait_for_restore:
                target = None
            if choices is None:
                choices=[c["id"] for c in self.candidates(db,account)]
            status = "clarify" if action=="clarify" or wait_for_restore else "queued"
            if reuse:
                db.execute("""UPDATE dispatches SET text=?,action=?,target_id=?,candidates=?,status=?,
                            error=NULL,version=version+1 WHERE account=? AND id=?""",
                           (body,action,target,json.dumps(choices),status,account,did))
                db.execute("UPDATE records SET text=? WHERE account=? AND dispatch_id=? AND role='dispatch'",
                           (body,account,did))
                reuse=None
            else:
                db.execute("""INSERT INTO dispatches(account,id,request_id,text,action,target_id,candidates,status)
                           VALUES(?,?,?,?,?,?,?,?)""",(account,did,rid,body,action,target,json.dumps(choices),status))
                self.store.record(db,account,entry["id"],rid,did,"dispatch",body,at)
            if action=="summary":
                self.summary_scope(db,account,did,body)
            if action=="clarify" or wait_for_restore:
                self.store.event(db,account,"clarify",rid,entry["id"],did)
            else:
                self.queue(db,account,did,target,entry["id"],at,at_admission=True)

    def route_loop(self):
        while not self.closing.is_set():
            try:
                if self.route_next():
                    continue
            except Exception:
                logging.getLogger(__name__).exception("Conversation routing error")
            self.route_wake.wait(.5)
            self.route_wake.clear()

    def explicit(self,db,account,entry,target_id,reply_to):
        if target_id:
            if self.store.conv(db,account,target_id)["kind"]=="main":
                raise Error(400,"请选择二级会话")
        if reply_to:
            source = self.store.source_in(db,account,reply_to)
            if source["role"]!="assistant":
                raise Error(400,"请回复一条执行结果")
            related = source["conversation_id"]
            if source["dispatch_id"]:
                d = self.store.dispatch(db,account,source["dispatch_id"])
                if d["result_id"]==reply_to:
                    related = d["target_id"]
            if self.store.conv(db,account,related)["kind"]=="main":
                related = destination(self.store,db,account,"direct")
            if target_id and target_id!=related:
                raise Error(409,"指定会话与来源不一致")
            target_id = related
        if entry["kind"]=="child":
            if target_id and target_id!=entry["id"]:
                raise Error(409,"当前窗口消息只能发送到本会话")
            return entry["id"]
        if target_id and db.execute("SELECT 1 FROM inbox_native_unavailable WHERE account=? AND conversation_id=?",
                                    (account,target_id)).fetchone():
            raise Error(404,"会话不可用")
        return target_id

    @staticmethod
    def validate_plan(plan,text,options):
        fallback = [{"action":"clarify","text":text,"candidates":options}]
        if not isinstance(plan,list) or not 1<=len(plan)<=32:
            return fallback
        end = 0
        for part in plan:
            if not isinstance(part,dict) or part.get("action") not in ("new","existing","clarify","direct","summary"):
                return fallback
            body = part.get("text")
            if not isinstance(body,str) or not body.strip() or text.find(body,end)<0:
                return fallback
            end = text.index(body,end)+len(body)
            if part["action"]=="existing" and part.get("target") not in options:
                return fallback
            if part["action"]=="new" and ("title" in part and
                    (not isinstance(part["title"],str) or not part["title"].strip() or len(part["title"])>256)):
                return fallback
            if part["action"]=="clarify":
                choices=part.get("candidates",options)
                if not isinstance(choices,list) or any(cid not in options for cid in choices):
                    return fallback
        if len(plan)==1:
            return [dict(plan[0],text=text)]
        return plan

    def queue(self,db,account,did,target,entry,at,include_input=True,at_admission=False,moved=None):
        d = self.store.dispatch(db,account,did)
        aid = uid()
        params = db.execute("SELECT params FROM requests WHERE account=? AND id=?",
                            (account, d["request_id"])).fetchone()[0]
        prompt = worker_prompt(d["text"], request_materials(params))
        db.execute("INSERT INTO attempts(account,id,dispatch_id,target_id,text,status) VALUES(?,?,?,?,?,'queued')",
                   (account,aid,did,target,prompt))
        if not include_input:
            db.execute("""INSERT INTO retry_positions SELECT a.account,?,coalesce(p.position,a.seq)
                       FROM attempts a LEFT JOIN retry_positions p ON (p.account,p.attempt_id)=(a.account,a.id)
                       WHERE a.account=? AND a.id=?""",(aid,account,d["submission_id"]))
        db.execute("""UPDATE dispatches SET target_id=?,submission_id=?,status='queued',pending_target_id=NULL,
                   error=NULL,result_id=NULL,sources='[]' WHERE account=? AND id=?""",(target,aid,account,did))
        if moved:
            db.execute("UPDATE records SET conversation_id=?,evidence=1 WHERE account=? AND id=?",
                       (target,account,moved))
            if entry != target:
                self.store.display(db,account,target,moved)
        elif include_input:
            original=db.execute("""SELECT id FROM records WHERE account=? AND request_id=? AND dispatch_id IS NULL
                                AND conversation_id=? AND role='user' AND text=?""",
                                (account,d["request_id"],target,d["text"])).fetchone()
            if original:
                db.execute("UPDATE records SET dispatch_id=?,evidence=? WHERE account=? AND id=?",
                           (did,d["action"]!="summary",account,original["id"]))
            else:
                self.store.record(db,account,target,d["request_id"],did,"user",d["text"],at,
                                  evidence=d["action"]!="summary",show=entry!=target)
        if include_input and not moved and self.store.assistant and d["action"]!="summary":
            source=db.execute("""SELECT r.id,q.text original FROM records r JOIN requests q
                ON q.account=r.account AND q.id=r.request_id WHERE r.account=? AND r.dispatch_id=?
                AND r.conversation_id=? AND r.role='user' ORDER BY r.rowid DESC LIMIT 1""",(account,did,target)).fetchone()
            if source:
                self.store.assistant.dispatch_input(db,account,source["id"],d["text"],source["original"],
                                                    continued=bool(d["submission_id"]))
        if entry!=target and include_input:
            self.store.record(db,account,target,d["request_id"],did,"dispatch",d["text"],at)
        db.execute("UPDATE conversations SET updated_at=?,summary=? WHERE account=? AND id=?",
                   (at,d["text"][:180],account,target))
        position=self.store.event(db,account,"queued",d["request_id"],target,did)
        if include_input:
            if at_admission:
                position=db.execute("""SELECT id FROM events WHERE account=? AND request_id=? AND kind='accepted'
                                    ORDER BY id LIMIT 1""",(account,d["request_id"])).fetchone()[0]
            db.execute("INSERT INTO retry_positions VALUES(?,?,?)",(account,aid,position))
        self.set_activity(db,account,did,target,d["request_id"],d["action"],d["text"],at,"排队中")

    def set_activity(self,db,account,did,target,rid,action,text,at,label=None):
        if action=="summary":
            return
        db.execute("UPDATE records SET evidence=0 WHERE account=? AND dispatch_id=? AND kind='status' AND evidence=1",
                   (account,did))
        if label:
            self.store.record(db,account,target,rid,did,"system",label+" · "+text,at,True,kind="status",show=False)

    def check_version(self, d, version):
        if d["version"]!=version:
            raise Error(409,"此投递已变更，请刷新")

    def decision(self,db,account,key,params,rid):
        if key is None:
            return None
        valid_text(key,"操作编号",256)
        args=json.dumps(params,ensure_ascii=False)
        old=db.execute("SELECT params,request_id FROM decisions WHERE account=? AND key=?",(account,key)).fetchone()
        if old:
            if old["params"]!=args:
                raise Error(409,"同一操作编号已用于其他内容")
            return self.store.req(db,account,old["request_id"])
        db.execute("INSERT INTO decisions VALUES(?,?,?,?)",(account,key,args,rid))

    def choice(self,account,request_id,dispatch_id,expected_version,target_id=None,title=None,detail=None,idempotency_key=None,restore=False):
        if type(restore) is not bool:
            raise Error(400,"恢复参数无效")
        params=["choice",request_id,dispatch_id,expected_version,target_id,title,detail]
        if restore:
            params.append(True)
        with self.store.tx(True) as db:
            d = self.store.dispatch(db,account,dispatch_id)
            if d["request_id"]!=request_id:
                raise Error(404,"记录不存在")
            refining=bool(detail and not target_id and title is None)
            if not refining:
                previous=self.decision(db,account,idempotency_key,params,request_id)
                if previous:
                    return previous
            elif idempotency_key:
                old=db.execute("SELECT 1 FROM decisions WHERE account=? AND key=?",(account,idempotency_key)).fetchone()
                if old:
                    return self.decision(db,account,idempotency_key,params,request_id)
            self.check_version(d,expected_version)
            if d["status"]!="clarify":
                raise Error(409,"已经选择会话")
            if target_id is not None:
                conv = self.store.conv(db,account,target_id)
                if restore and conv["archived"] and target_id in d["candidates"]:
                    db.execute("UPDATE conversations SET archived=0,version=version+1,updated_at=? WHERE account=? AND id=?",
                               (self.now().isoformat(),account,target_id))
                    self.store.event(db,account,"conversation",conversation_id=target_id)
                self.target(db,account,target_id)
            req = self.store.req(db,account,request_id)
            if refining:
                # Preserve the original request and refine its available destinations.
                # The optional router is called outside the write transaction below.
                pass
            else:
                if target_id is None:
                    entry=self.store.conv(db,account,req["entry_id"])
                    target_id=self.store.new_conv(db,account,title or d["text"][:36],entry["main_id"])["id"]
                db.execute("UPDATE dispatches SET action=CASE WHEN action IN ('direct','summary') THEN action ELSE 'existing' END,version=version+1 WHERE account=? AND id=?",
                           (account,dispatch_id))
                self.queue(db,account,dispatch_id,target_id,req["entry_id"],self.now().isoformat())
                self.wake.set()
                return self.store.req(db,account,request_id)
        detail = valid_text(detail,"补充说明")
        joined = d["text"]+"\n"+detail
        with self.store.tx() as db:
            plan_epoch = self.store.privacy_epoch(db,account)
            options = self.route_candidates(db,dict(account=account,id=request_id,text=joined))
        try:
            plan=self.router(joined,options)
        except Exception:
            plan=None
        with self.store.tx(True) as db:
            previous=self.decision(db,account,idempotency_key,params,request_id)
            if previous:
                return previous
            fresh=self.store.dispatch(db,account,dispatch_id)
            self.check_version(fresh,expected_version)
            active=[c["id"] for c in self.candidates(db,account)]
            if plan_epoch is not None and plan_epoch != self.store.privacy_epoch(db,account):
                plan = None
            plan=self.validate_plan(plan,joined,active)
            part=plan[0] if len(plan)==1 else {"action":"clarify"}
            db.execute("""UPDATE dispatches SET text=?,version=version+1,candidates=? WHERE account=? AND id=?""",
                       (joined,json.dumps(part.get("candidates",active)),account,dispatch_id))
            if part["action"]=="existing" and self.store.conv(db,account,part["target"])["archived"]:
                db.execute("UPDATE dispatches SET candidates=? WHERE account=? AND id=?",
                           (json.dumps([part["target"]]),account,dispatch_id))
                self.store.event(db,account,"clarify",request_id,req["entry_id"],dispatch_id)
            elif part["action"] in ("existing","new"):
                entry=self.store.conv(db,account,req["entry_id"])
                target=part.get("target") or self.store.new_conv(db,account,part.get("title") or detail[:36],entry["main_id"])["id"]
                db.execute("UPDATE dispatches SET action=? WHERE account=? AND id=?",(part["action"],account,dispatch_id))
                self.queue(db,account,dispatch_id,target,req["entry_id"],self.now().isoformat())
            else:
                self.store.event(db,account,"clarify",request_id,req["entry_id"],dispatch_id)
            self.wake.set()
            return self.store.req(db,account,request_id)

    def retire_display(self,db,account,d,entry,new_target,at,unstarted):
        old=d["target_id"]
        # Keep actually sent rounds discoverable in the old conversation.
        if old!=entry:
            cards=list(db.execute("""SELECT id FROM records WHERE account=? AND conversation_id=?
                                  AND dispatch_id=? AND role='dispatch'""",(account,old,d["id"])))
            for card in cards:
                if unstarted:
                    db.execute("DELETE FROM timeline_items WHERE account=? AND record_id=?",(account,card["id"]))
                else:
                    db.execute("UPDATE records SET role='system',text='此投递已改派' WHERE account=? AND id=?",
                               (account,card["id"]))
        if unstarted:
            db.execute("""DELETE FROM timeline_items WHERE account=? AND record_id IN
                       (SELECT id FROM records WHERE account=? AND dispatch_id=? AND conversation_id=? AND role='user')""",
                       (account,account,d["id"],old))
            db.execute("""UPDATE records SET evidence=0 WHERE account=? AND dispatch_id=? AND conversation_id=?
                       AND role='user'""",(account,d["id"],old))
        elif d["result_id"]:
            self.store.display(db,account,old,d["result_id"])
        self.store.event(db,account,"redirected",d["request_id"],old,d["id"])

    def redirect(self,account,dispatch_id,target_id,expected_version,confirm=False,idempotency_key=None):
        with self.store.tx(True) as db:
            d=self.store.dispatch(db,account,dispatch_id)
            if d["action"]=="summary":
                raise Error(409,"回顾保留在原会话中")
            self.target(db,account,target_id)
            previous=self.decision(db,account,idempotency_key,["redirect",dispatch_id,target_id,expected_version,confirm],d["request_id"])
            if previous:
                return previous
            self.check_version(d,expected_version)
            req=self.store.req(db,account,d["request_id"])
            status=d["status"]
            if target_id==d["target_id"] or status in ("clarify",):
                raise Error(409,"请选择其他会话")
            at=self.now().isoformat()
            db.execute("UPDATE dispatches SET version=version+1 WHERE account=? AND id=?",(account,dispatch_id))
            if not d["target_id"] and not d["submission_id"] and d["action"]=="clarify":
                if status != "failed":
                    raise Error(409,"正在重新分派，请稍后重试")
                db.execute("UPDATE dispatches SET action='existing' WHERE account=? AND id=?",(account,dispatch_id))
                self.queue(db,account,dispatch_id,target_id,req["entry_id"],at)
            elif status in ("running","unknown","failed"):
                db.execute("UPDATE attempts SET superseded=1 WHERE account=? AND id=?",(account,d["submission_id"]))
                db.execute("UPDATE dispatches SET status='confirm_redirect',pending_target_id=? WHERE account=? AND id=?",
                           (target_id,account,dispatch_id))
                self.store.event(db,account,"confirm_redirect",d["request_id"],d["target_id"],dispatch_id)
            else:
                if status=="confirm_redirect" and (not confirm or target_id!=d["pending_target_id"]):
                    raise Error(409,"需确认在指定会话续办")
                moved = None
                if status == "queued":
                    original = db.execute("""SELECT id FROM records WHERE account=? AND dispatch_id=?
                        AND conversation_id=? AND role='user' ORDER BY rowid DESC LIMIT 1""",
                        (account,dispatch_id,d["target_id"])).fetchone()
                    moved = original["id"] if original else None
                if self.store.assistant:
                    self.store.assistant.handoff(db,account,dispatch_id,target_id,at,moved=moved)
                self.retire_display(db,account,d,req["entry_id"],target_id,at,status=="queued")
                if status=="completed":
                    db.execute("UPDATE dispatches SET target_id=? WHERE account=? AND id=?",(target_id,account,dispatch_id))
                    if target_id!=req["entry_id"]:
                        self.store.record(db,account,target_id,d["request_id"],dispatch_id,"dispatch",d["text"],at)
                    self.store.event(db,account,"corrected",d["request_id"],target_id,dispatch_id)
                else:
                    if status=="queued":
                        db.execute("UPDATE attempts SET superseded=1,status='cancelled' WHERE account=? AND id=?",
                                   (account,d["submission_id"]))
                    self.queue(db,account,dispatch_id,target_id,req["entry_id"],at,moved=moved)
            self.wake.set()
            return self.store.req(db,account,d["request_id"])

    def retry(self,account,dispatch_id,expected_version,idempotency_key=None):
        with self.store.tx(True) as db:
            d=self.store.dispatch(db,account,dispatch_id)
            previous=self.decision(db,account,idempotency_key,["retry",dispatch_id,expected_version],d["request_id"])
            if previous:
                return previous
            self.check_version(d,expected_version)
            if d["status"] not in ("unknown","failed"):
                raise Error(409,"当前状态不能重试")
            if (d["status"]=="failed" and not d["target_id"] and not d["submission_id"]
                    and d["action"]=="clarify" and d.get("error_code")):
                rid=d["request_id"]
                req=self.store.req(db,account,rid)
                self.store.conv(db,account,req["entry_id"],active=True)
                db.execute("""UPDATE dispatches SET status='queued',error=NULL,version=version+1
                              WHERE account=? AND id=?""",(account,dispatch_id))
                db.execute("INSERT INTO routing_jobs(account,request_id) VALUES(?,?)",(account,rid))
                self.store.event(db,account,"queued",rid,req["entry_id"],dispatch_id)
                self.route_wake.set()
                return self.store.req(db,account,rid)
            self.store.conv(db,account,d["target_id"],active=True)
            req=self.store.req(db,account,d["request_id"])
            db.execute("UPDATE attempts SET superseded=1 WHERE account=? AND id=?",(account,d["submission_id"]))
            db.execute("UPDATE dispatches SET version=version+1 WHERE account=? AND id=?",(account,dispatch_id))
            self.queue(db,account,dispatch_id,d["target_id"],req["entry_id"],self.now().isoformat(),include_input=False)
            self.wake.set()
            return self.store.req(db,account,d["request_id"])

    def job(self,db,account,aid):
        return require(db.execute("""SELECT a.*,d.action,d.text dispatch_text,r.params request_params,
                       r.timezone,r.created_at,r.entry_id,r.id request_id
                       FROM attempts a JOIN dispatches d ON (d.account,d.id)=(a.account,a.dispatch_id)
                       JOIN requests r ON (r.account,r.id)=(d.account,d.request_id)
                       WHERE a.account=? AND a.id=?""",(account,aid)).fetchone())

    def claim(self):
        with self.store.tx(True) as db:
            # An older unassigned request might still target this conversation.
            # Once routed, only its actual target is ordered. Clarifications have no attempt.
            first=db.execute("""WITH active AS (
                          SELECT a.*,d.seq part,coalesce(r.position,a.seq) position FROM attempts a JOIN dispatches d
                          ON (a.account,a.dispatch_id)=(d.account,d.id) LEFT JOIN retry_positions r
                          ON (a.account,a.id)=(r.account,r.attempt_id) WHERE a.status IN ('queued','unknown','running')),
                          undecided AS (SELECT j.account,min(e.id) earliest FROM routing_jobs j JOIN events e ON
                          (e.account,e.request_id)=(j.account,j.request_id) AND e.kind='accepted' GROUP BY j.account)
                          SELECT a.account,a.id FROM active a WHERE a.status='queued' AND a.superseded=0
                          AND NOT EXISTS (SELECT 1 FROM undecided u WHERE u.account=a.account AND u.earliest<a.position)
                          AND NOT EXISTS (SELECT 1 FROM active p WHERE p.account=a.account AND p.target_id=a.target_id
                          AND (p.status='running' OR ((p.position,p.part)<(a.position,a.part) AND p.superseded=0)))
                          ORDER BY a.position,a.part,a.seq LIMIT 1""").fetchone()
            if not first:
                return None
            account,aid=first
            row=self.job(db,account,aid)
            if row["action"]!="summary":
                db.execute("INSERT OR IGNORE INTO history_cursors(account,conversation_id) VALUES(?,?)",
                           (account,row["target_id"]))
            db.execute("UPDATE attempts SET status='running' WHERE account=? AND id=?",(account,aid))
            db.execute("UPDATE dispatches SET status='running',version=version+1 WHERE account=? AND id=?",
                       (account,row["dispatch_id"]))
            self.store.event(db,account,"running",row["request_id"],row["target_id"],row["dispatch_id"])
            self.set_activity(db,account,row["dispatch_id"],row["target_id"],row["request_id"],row["action"],
                              row["dispatch_text"],self.now().isoformat(),"执行中")
            return row

    def accept_native_failure(self,account,cid,admission,result):
        """Only a durable, matching terminal failure can release an uncertain task."""
        sub=result.get("submission_id")
        code=result.get("failure_code")
        if (not all(isinstance(s,str) and s for s in (sub,admission,code))
                or code not in TURN_NOTICES):
            return True
        with self.store.tx() as db:
            proof=db.execute("""SELECT a.status,p.admission_id,p.failure FROM attempts a
                JOIN hermes_proofs p ON (a.account,a.id,a.target_id)=(p.account,p.submission_id,p.conversation_id)
                WHERE a.account=? AND a.target_id=? AND a.id=? AND p.answer IS NULL
                AND a.result_id IS NULL AND a.status IN ('running','unknown')""",
                (account,cid,sub)).fetchone()
            if not proof:
                return True
            if not proof["admission_id"]:
                return False  # The submit acknowledgement may still be in flight.
            if proof["admission_id"] != admission:
                return True
            job=self.job(db,account,sub)
        message=TURN_NOTICES[code]
        if not proof["failure"]:
            with self.store.tx(True) as db:
                db.execute("""UPDATE hermes_proofs SET failure=? WHERE account=? AND submission_id=?
                    AND conversation_id=? AND admission_id=? AND answer IS NULL AND failure IS NULL""",
                    (message,account,sub,cid,admission))
        if proof["status"]=="running":
            # Let the worker close its tool scope before claiming the next task.
            return False
        self.finish(job,"failed",error=message,settled_at=self.now().isoformat())
        return True

    def accept_native_result(self,account,cid,result):
        """Project an authenticated settlement without resubmitting a lost turn."""
        self.store.apply_history(account,cid,[result],None,update_cursor=False)
        with self.store.tx() as db:
            attempt=db.execute("""SELECT a.id,a.status FROM attempts a JOIN inbox_native_links l
                         ON (a.account,a.target_id,a.id)=(l.account,l.conversation_id,l.submission_id)
                         WHERE a.account=? AND a.target_id=? AND a.id=? AND l.raw_id=?""",
                         (account,cid,result["submission_id"],result["id"])).fetchone()
            if not attempt:
                return True
            if attempt["status"]=="running":
                # Poll this receipt again if the live observer loses its response.
                return False
            if attempt["status"]!="unknown":
                return True
            job=self.job(db,account,attempt["id"])
        self.finish(job,"completed",answer=result["text"],settled_at=result["created_at"])
        return True

    def finish(self,row,status,answer=None,error=None,sources=(),settled_at=None,review_epoch=None):
        account,aid=row["account"],row["id"]
        with self.store.tx(True) as db:
            attempt=self.job(db,account,aid)
            if attempt["status"]!=("unknown" if settled_at else "running"):
                return
            did=row["dispatch_id"]
            d=self.store.dispatch(db,account,did)
            stale=attempt["superseded"] or d["submission_id"]!=aid
            if review_epoch is not None and review_epoch != self.store.privacy_epoch(db,account):
                status,answer,sources,error = "failed",None,(),"回顾期间资料已变更，请重试。"
            sid=None
            at=settled_at or self.now().isoformat()
            if answer is not None:
                evidence = (row["action"] != "summary" and not stale and status=="completed"
                            and not request_materials(attempt["request_params"]) and not tool_job(attempt["request_params"]))
                sid=self.store.final_answer(db,account,row["target_id"],row["request_id"],did,aid,
                                      answer,at,evidence=evidence,completed=status=="completed",
                                      kind="summary" if row["action"]=="summary" else ("superseded_result" if stale else "result"),show=bool(stale))
            db.execute("UPDATE attempts SET status=?,result_id=?,error=? WHERE account=? AND id=?",
                       (status,sid,error,account,aid))
            if not stale:
                self.set_activity(db,account,did,row["target_id"],row["request_id"],row["action"],d["text"],at)
                db.execute("""UPDATE dispatches SET status=?,result_id=?,sources=?,error=?,version=version+1
                           WHERE account=? AND id=?""",(status,sid,json.dumps(list(sources)),error,account,did))
                if answer is not None:
                    db.execute("UPDATE conversations SET updated_at=? WHERE account=? AND id=?",
                               (at,account,row["target_id"]))
            elif sid:
                # Show a late result even if its original child was only visited from the main window.
                if self.store.conv(db,account,row["entry_id"])["kind"]=="child":
                    self.store.display(db,account,row["entry_id"],sid)
                if d["submission_id"]==aid and d["status"]=="confirm_redirect":
                    db.execute("UPDATE dispatches SET result_id=? WHERE account=? AND id=?",(sid,account,did))
            self.store.event(db,account,"previous_attempt" if stale else status,row["request_id"],row["target_id"],did)
        self.wake.set()

    def summary_scope(self,db,account,did,text):
        from intelligence import summary_scope
        cached=db.execute("SELECT scope FROM summary_scopes WHERE account=? AND dispatch_id=?",(account,did)).fetchone()
        directory=self.store.directory(db,account)
        candidates=self.candidates(db,account)
        if cached:
            scope=json.loads(cached[0])
        else:
            scope=summary_scope(text,candidates)
            if scope["ids"] is None:
                scope["ids"]=[c["id"] for c in directory if c.get("purpose")!="review"]
            db.execute("INSERT INTO summary_scopes VALUES(?,?,?)",(account,did,json.dumps(scope,ensure_ascii=False)))
        if self.store.personal(account):
            disabled = {r[0] for r in db.execute("SELECT key FROM pa_mem_rules WHERE account=? AND kind='cid'",(account,))}
            scope["ids"]=[cid for cid in scope["ids"] if cid not in disabled]
        scope["titles"]=[c["title"] for c in candidates if c["id"] in scope["candidates"] and c["title"]]
        return scope

    def execute(self,row,recover=False):
        try:
            args=(row["account"],row["target_id"],row["id"],row["text"])
            sources=[]
            missing=[]
            review_epoch=None
            if row["action"]=="summary":
                from intelligence import summarize
                self.ensure_native(row["account"],row["target_id"])
                with self.store.tx(True) as db:
                    scope=self.summary_scope(db,row["account"],row["dispatch_id"],row["text"])
                    review_epoch=self.store.privacy_epoch(db,row["account"])
                if scope["needs_choice"]:
                    titles=scope["titles"]
                    answer="请在主窗口写明要比较的会话名称。可选会话包括"+"、".join(titles)+"。" if titles else "请写明要比较的项目名称。"
                    self.finish(row,"completed",answer=answer,review_epoch=review_epoch)
                    return
                ids=scope["ids"]
                sync_gaps=self.sync_history(row["account"],ids)
                records,read_gaps=self.store.review(row["account"],row["created_at"],ids)
                missing=sync_gaps+read_gaps
                result=(self.summarizer or summarize)(records,datetime.fromisoformat(row["created_at"]),
                                                       row["timezone"],missing,query=row["text"])
                allowed={record["id"] for record in records}
                sources=result["sources"]
                if any(sid not in allowed for sid in sources):
                    raise ValueError("汇总引用无法核对")
                answer=result["text"]
            elif recover:
                inspect=getattr(self.backend,"recover",None)
                answer=inspect(*args) if inspect else None
                if answer is None:
                    self.finish(row,"unknown",error="上次执行状态未知。请先核对外部结果，再决定是否重试。")
                    return
            else:
                self.ensure_native(row["account"],row["target_id"])
                answer=self.backend.run(*args)
            if not isinstance(answer,str) or not answer.strip():
                raise ValueError("未收到可读取的执行结果")
        except Exception as exc:
            # An adapter may explicitly identify ambiguous transport-side effects.
            ambiguous=getattr(exc,"unknown",recover or isinstance(exc,(TimeoutError,ConnectionError)))
            status="unknown" if ambiguous else "failed"
            self.finish(row,status,error=(str(exc) or "执行失败")[:2000])
            return
        self.finish(row,"failed" if missing else "completed",answer=answer,sources=sources,
                    error="部分会话未能核实，可重试回顾" if missing else None,review_epoch=review_epoch)

    def sync_history(self,account,scope=None):
        history=getattr(self.backend,"history",None)
        if not history:
            return []
        missing=[]
        with self.history_lock:
            for cid,title,cursor in self.store.histories(account):
                if scope is not None and cid not in scope:
                    continue
                try:
                    seen=set()
                    started=time.monotonic()
                    for page_index in range(self.history_pages):
                        rows=[]
                        incomplete=False
                        page=history(account,cid,cursor)
                        for raw in page["rows"]:
                            if raw.get("row_kind")=="compaction" or raw.get("role") not in ("user","assistant"):
                                continue
                            r=dict(raw)
                            r["id"]=r.get("id") or r.get("row_id")
                            r["created_at"]=r.get("created_at") or r.get("timestamp")
                            if not r["id"] or not r["created_at"] or r.get("truncated"):
                                missing.append(title+"（部分原文或时间缺失）")
                                incomplete=True
                                continue
                            rows.append(r)
                        next_cursor=page.get("cursor")
                        final=not page.get("has_more",bool(page["rows"]))
                        key=json.dumps(next_cursor,sort_keys=True)
                        if not final and (next_cursor is None or key in seen or next_cursor==cursor):
                            raise ValueError("历史游标未推进")
                        seen.add(key)
                        if next_cursor is not None and not incomplete:
                            cursor=next_cursor
                        self.store.apply_history(account,cid,rows,cursor,page.get("reset",False),final and not incomplete)
                        if incomplete or final:
                            break
                        # Small histories usually end in an extra empty page. Allow normal
                        # network latency for those pages before enforcing a time budget.
                        if page_index>=3 and time.monotonic()-started>20:
                            raise ValueError("历史核对将在重试时继续")
                    else:
                        raise ValueError("历史分页超过本次核对预算")
                except Exception:
                    missing.append(title+" ("+cid+")")
        return missing

    def work(self):
        while not self.closing.is_set():
            try:
                with self.recovery_lock:
                    recovered=self.recovery.pop() if self.recovery else None
                if recovered:
                    self.execute(recovered,recover=True)
                    continue
                job=self.claim()
                if job:
                    self.execute(job)
                    continue
            except Exception:
                logging.getLogger(__name__).exception("Conversation worker error")
            self.wake.wait(.2)
            self.wake.clear()

    def start(self):
        if self.threads:
            return
        # A second HTTP process can serve reads, but must never recover an active owner's attempts.
        lock=open(str(self.store.path)+".worker.lock","a+b")
        try:
            if os.name=="nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            lock.close()
            raise RuntimeError("此账本已有执行协调器")
        self.lockfile=lock
        self.recovery_lock=threading.Lock()
        with self.store.tx() as db:
            self.recovery=[self.job(db,r["account"],r["id"]) for r in db.execute(
                "SELECT account,id FROM attempts WHERE status='running' ORDER BY seq DESC")]
        self.closing.clear()
        self.threads=[threading.Thread(target=self.work,name="personal-worker-"+str(i),daemon=True)
                      for i in range(self.workers)]
        self.threads.append(threading.Thread(target=self.route_loop,name="conversation-router",daemon=True))
        if self.store.assistant:
            self.threads.append(threading.Thread(target=self.store.assistant.run,args=(self.closing,),
                                                 name="personal-assistant",daemon=True))
        if all(hasattr(self.backend,key) for key in ("native_bindings","history","accounts")):
            from native_sync import NativeHistoryWatcher
            self.threads.append(threading.Thread(target=NativeHistoryWatcher(self).run,name="native-history",daemon=True))
        for thread in self.threads:
            thread.start()

    def stop(self):
        self.closing.set()
        self.wake.set()
        self.route_wake.set()
        for thread in self.threads:
            thread.join(timeout=2)
        if any(thread.is_alive() for thread in self.threads):
            # Keep the process lock until all calls return, or the process exits.
            return
        self.threads=[]
        if self.lockfile:
            self.lockfile.close()
            self.lockfile=None
