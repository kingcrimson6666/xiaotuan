import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path

from engine import Engine
from hermes_backend import HermesBackend
from store import Error, Store


class NativeInterop(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.store = Store(root/"ledger.sqlite")
        self.homes = {account: root/account for account in ("owner","other")}
        self.backend = HermesBackend({"database":str(self.store.path),
            "accounts":{key:{"hermes_home":str(path)} for key,path in self.homes.items()}})
        for home in self.homes.values():
            home.mkdir()
            db = sqlite3.connect(home/"state.db")
            db.executescript("""
                CREATE TABLE state_meta(key TEXT PRIMARY KEY,value TEXT);
                CREATE TABLE sessions(id TEXT PRIMARY KEY,source TEXT,created_source TEXT,parent_session_id TEXT,
                    user_id TEXT,title TEXT,archived INTEGER,hidden INTEGER,last_activity_at REAL,started_at REAL,
                    runtime_revision INTEGER);
                CREATE TABLE messages(id INTEGER PRIMARY KEY,session_id TEXT,role TEXT,active INTEGER,content TEXT,timestamp REAL);
            """)
            db.close()
        self.now = datetime.now(timezone.utc)
        self.mutations = []
        @asynccontextmanager
        async def connect(account):
            class Rpc:
                async def call(_,method,**params):
                    if method == "runtime.describe":
                        return {"capabilities":["session-transcript-v1"]}
                    if method == "session.create":
                        sid = params["request_id"]
                        self.row(sid,None,account=account,surface="cli",text="")
                        return {"session_id":sid}
                    self.assertEqual(method,"session.mutate")
                    field = {"rename":"title","archive":"archived"}[params["operation"]]
                    db = sqlite3.connect(self.homes[account]/"state.db")
                    changed = db.execute(f"UPDATE sessions SET {field}=?,runtime_revision=runtime_revision+1 "
                               "WHERE id=? AND runtime_revision=?",
                               (params["payload"][field],params["session_id"],params["expected_revision"])).rowcount
                    db.commit()
                    db.close()
                    self.assertEqual(changed,1)
                    self.mutations.append(params)
                    return {"revision":params["expected_revision"]+1}
            yield Rpc()
        self.backend._connect = connect
        self.engine = Engine(self.store,self.backend,inline_routing=True)

    def row(self,logical,title,*,stored=None,account="owner",surface="desktop",hidden=0,archived=0,
            foreign=False,text="完成了样品验收"):
        home = self.homes[account]
        db = sqlite3.connect(home/"state.db")
        principal = "uid:" + str(os.getuid() if hasattr(os,"getuid") else (home/"state.db").stat().st_uid)
        receipt = dict(session_id=logical,entry={"session_id":stored or logical},profile_id=str(home.resolve()),
                       principal_id="elsewhere" if foreign else principal)
        db.execute("INSERT INTO state_meta VALUES(?,?)",("gateway.local_policy.v1:"+logical,json.dumps(receipt)))
        at = self.now.timestamp()-1
        for sid in dict.fromkeys((logical,stored or logical)):
            db.execute("INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (sid,"local",surface,None,None,title,archived,hidden,at,at,3))
        db.execute("INSERT INTO messages(session_id,role,active,content) VALUES(?,'user',1,?)",(stored or logical,text))
        db.commit()
        db.close()

    def test_native_session_and_followup_route_to_same_owner_and_physical_segment(self):
        self.row("root","采购讨论",stored="compressed-tip")
        self.row("private","内部会话",hidden=1)
        self.row("foreign","其他登录身份",foreign=True)
        self.row("other","另一个账户",account="other")
        mappings = self.engine.native_bindings("owner")
        self.assertEqual(list(mappings.values()),["compressed-tip"])
        cid = next(iter(mappings))
        self.assertEqual(self.backend._binding("owner",cid),"root")
        self.assertEqual(self.engine.native_bindings("owner"),mappings)
        self.assertEqual(list(self.engine.native_bindings("other").values()),["other"])
        main = self.store.open("owner")["main_id"]
        result = self.engine.submit("owner","continue",main,"继续样品验收")
        self.assertEqual(result["dispatches"][0]["target_id"],cid)
        result = self.engine.submit("owner","recap",main,"这周我都做了什么")
        did = result["dispatches"][0]["id"]
        calls = []
        def history(account,conversation,cursor):
            calls.append(conversation)
            return {"rows":[] if cursor or conversation!=cid else [{"id":"raw","role":"user","text":"完成了样品验收",
                         "created_at":self.now.isoformat()}],"cursor":"end","has_more":False}
        self.backend.history = history
        with self.store.tx() as db:
            summary = self.engine.job(db,"owner",result["dispatches"][0]["submission_id"])
        with self.store.tx(True) as db:
            db.execute("UPDATE attempts SET status='running' WHERE id=?",(summary["id"],))
        self.engine.execute(summary)
        part = self.store.request("owner","recap")["dispatches"][0]
        self.assertEqual((part["status"],calls),("completed",[cid]))
        self.assertIn("完成了样品验收",part["result"])
        self.engine.sync_history("owner")
        self.assertEqual([s["text"] for s in self.store.review("owner",self.now.isoformat())[0]].count("完成了样品验收"),1)
        with self.assertRaises(Error):
            self.engine.redirect("owner",did,cid,part["version"])

    def test_unchanged_native_directory_can_open_during_an_unrelated_write(self):
        self.row("logical","交付",stored="current")
        before = self.engine.native_bindings("owner")
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.store.tx(True):
                refresh = pool.submit(self.engine.native_bindings,"owner")
                self.assertEqual(refresh.result(timeout=1),before)
        self.assertFalse(self.mutations)
        with closing(sqlite3.connect(self.homes["owner"]/"state.db")) as db:
            db.execute("UPDATE sessions SET title='交付计划' WHERE id='current'")
            db.commit()
        self.engine.native_bindings("owner")
        self.assertIn("交付计划", str(self.store.open("owner")["conversations"]))

    def test_compression_preserves_assistant_intake_and_retires_old_segments(self):
        from assistant.service import Assistant
        from security.memory_relay import recall_for_turn
        assistant = Assistant(self.store, ("owner", "other"), clock=lambda: self.now)
        self.row("logical", "压缩会话", stored="segment-1")
        self.row("foreign", "其他账号", account="other", stored="foreign-segment")
        cid, = self.engine.native_bindings("owner")
        self.engine.native_bindings("other")

        def command(stored, action="native_turn", text="我住在杭州"):
            assistant.command("owner", {"command_id": action + stored + text, "action": action,
                "target_id": cid, "payload": {"stored_id": stored, "text": text, "submission_id": text}})

        def recall(sid):
            return recall_for_turn(self.store.path, "owner", sid, "我现在住在哪里", now=self.now)

        command("segment-1")
        assistant.tick()
        self.assertIn("杭州", recall("segment-1"))
        self.assertIn("杭州", recall("logical"))
        with closing(sqlite3.connect(self.homes["owner"]/"state.db")) as db:
            db.execute("UPDATE sessions SET id='segment-2' WHERE id='segment-1'")
            db.execute("UPDATE state_meta SET value=json_set(value,'$.entry.session_id','segment-2')")
            db.commit()
        self.assertEqual(self.engine.native_bindings("owner"), {cid: "segment-2"})
        for stale in ("foreign-segment", "segment-1", "logical"):
            with self.subTest(stored=stale), self.assertRaises(Error) as err:
                command(stale, "native_control", "取消提醒")
            self.assertEqual(err.exception.status, 403)
        self.assertFalse(recall("segment-1"))
        self.assertIn("杭州", recall("segment-2"))
        command("segment-2", text="明天九点提醒我交材料")
        assistant.tick()
        self.assertEqual(len(assistant.state("owner")["items"]), 1)
        for op in ("native_control", "native_turn"):
            command("segment-2", op, "取消交材料的提醒")
        assistant.tick()
        self.assertEqual(assistant.state("owner")["items"][0]["status"], "cancelled")
        with closing(sqlite3.connect(self.homes["owner"]/"state.db")) as db:
            db.execute("UPDATE sessions SET hidden=1 WHERE id='logical'")
            db.commit()
        self.assertEqual(self.engine.native_bindings("owner"), {})
        self.assertFalse(recall("logical"))
        self.assertFalse(recall("segment-2"))
        with self.assertRaises(Error):
            command("segment-2", text="明天八点提醒我发材料")

    def test_hidden_logical_id_cannot_register_new_reminders(self):
        from assistant.service import Assistant
        assistant = Assistant(self.store, ("owner",))
        self.row("ordinary", "会话")
        cid, = self.engine.native_bindings("owner")
        self.backend.directory.refresh(self.store, "owner", [])
        with self.assertRaises(Error) as err:
            assistant.command("owner", {"command_id": "m", "action": "native_turn", "target_id": cid,
                "payload": {"stored_id": "ordinary", "text": "明天九点提醒我交材料", "submission_id": "m1"}})
        self.assertEqual(err.exception.status, 403)

    def test_native_archives_restore_and_product_renames_are_bidirectional(self):
        self.row("route","初稿",archived=1)
        cid = next(iter(self.engine.native_bindings("owner")))
        with self.store.tx() as db:
            conv = self.store.conv(db,"owner",cid)
            self.assertTrue(conv["archived"])
            self.assertEqual([(c["id"],c["archived"]) for c in self.engine.candidates(db,"owner")],[(cid,True)])
        self.store.patch("owner",cid,conv["version"],title="产品手动命名",archived=False)
        self.engine.native_bindings("owner")
        self.assertEqual([m["operation"] for m in self.mutations],["rename","archive"])
        db=sqlite3.connect(self.homes["owner"]/"state.db")
        db.execute("UPDATE sessions SET title='桌面改名',archived=1 WHERE id='route'")
        db.commit()
        db.close()
        self.engine.native_bindings("owner")
        with self.store.tx() as db:
            conv = self.store.conv(db,"owner",cid)
            self.assertEqual((conv["title"],conv["archived"]),("桌面改名",True))
        self.assertEqual(len(self.mutations),2)

    def test_product_child_retains_binding_when_native_title_is_already_taken(self):
        self.row("new-product",None,surface="cli")
        self.row("another-native","合同")
        child = self.store.create("owner","合同")["id"]
        with self.store.tx(True) as db:
            self.backend._save_binding(db,"owner",child,"new-product")
        mapping = self.engine.native_bindings("owner")
        self.assertEqual(mapping[child],"new-product")
        self.assertEqual(len(mapping),2)
        self.assertEqual(self.mutations[0]["payload"]["title"],"合同 · "+child[:8])
        self.engine.native_bindings("owner")
        self.assertEqual(len(self.mutations),1)

    def test_retry_uses_original_summary_sources_after_a_native_rename(self):
        self.row("first","预算")
        self.row("second","旅行")
        bindings=self.engine.native_bindings("owner")
        original=set(bindings)
        main=self.store.open("owner")["main_id"]
        self.engine.submit("owner","compare",main,"比较预算和旅行两个项目的进展")
        def unavailable(*args):
            raise OSError("temporarily unavailable")
        self.backend.history=unavailable
        self.engine.execute(self.engine.claim())
        part=self.store.request("owner","compare")["dispatches"][0]
        self.assertEqual(part["status"],"failed")
        db=sqlite3.connect(self.homes["owner"]/"state.db")
        db.execute("UPDATE sessions SET title='行程' WHERE id='second'")
        db.commit()
        db.close()
        self.row("third","旅行")
        self.engine.native_bindings("owner")
        retried=[]
        def history(account,cid,cursor):
            retried.append(cid)
            return {"rows":[],"cursor":"end","has_more":False}
        self.backend.history=history
        self.engine.retry("owner",part["id"],part["version"])
        self.engine.execute(self.engine.claim())
        self.assertEqual(set(retried),original)

    def test_hidden_native_session_leaves_the_router_and_can_be_restored(self):
        self.row("native","初稿")
        cid=next(iter(self.engine.native_bindings("owner")))
        db=sqlite3.connect(self.homes["owner"]/"state.db")
        db.execute("UPDATE sessions SET hidden=1")
        db.commit()
        self.assertEqual(self.engine.native_bindings("owner"),{})
        with self.store.tx() as ledger:
            self.assertEqual(self.engine.candidates(ledger,"owner"),[])
        db.execute("UPDATE sessions SET hidden=0")
        db.commit()
        db.close()
        self.assertEqual(self.engine.native_bindings("owner"),{cid:"native"})
        with self.store.tx() as ledger:
            self.assertFalse(self.store.conv(ledger,"owner",cid)["archived"])

    def test_native_watcher_requires_terminal_receipt_even_after_transcript_sync(self):
        from native_sync import NativeHistoryWatcher
        self.row("direct","原生直聊")
        path=self.homes["owner"]/"state.db"
        now=datetime.now(timezone.utc).timestamp()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE session_admissions(seq INTEGER PRIMARY KEY, admission_id TEXT,
                       target_session_id TEXT, request_id TEXT,status TEXT,outcome TEXT)""")
            db.execute("INSERT INTO session_admissions VALUES(1,'receipt','direct','prompt','started',NULL)")
            db.execute("INSERT INTO messages VALUES(2,'direct','assistant',1,'正文',?)",(now,))
        raw=self.backend._row(dict(row_id=2,role="assistant",text="正文",timestamp=now))
        self.backend.history=lambda *args:dict(rows=[raw],cursor="end",has_more=False)
        watcher=NativeHistoryWatcher(self.engine)
        watcher.poll("owner")
        first=self.store.open("owner")["conversations"][1]
        self.assertFalse(first["unread"])
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE session_admissions SET status='terminal',outcome='completed'")
            proof={"result":{"persisted_turn":{"final_assistant_row_id":2},"final_response":"正文"}}
            db.execute("INSERT INTO state_meta VALUES('gateway.admission.result.v1.receipt',?)",(json.dumps(proof),))
        watcher.poll("owner")
        final=self.store.open("owner")["conversations"][1]
        self.assertTrue(final["unread"])
        self.assertEqual(self.store.source("owner",final["result_record_id"])["native_row_id"],"2")
        self.store.mark_read("owner",first["id"],final["latest_result_seq"])
        NativeHistoryWatcher(self.engine).poll("owner")
        again=self.store.open("owner")["conversations"][1]
        self.assertFalse(again["unread"])
        self.assertEqual(again["latest_result_seq"],final["latest_result_seq"])

    def test_terminal_receipt_reconciles_unknown_after_observer_race_without_a_resend(self):
        self.row("owned","原生会话")
        cid=next(iter(self.engine.native_bindings("owner")))
        self.engine.submit("owner","lost",cid,"写一份通知")
        job=self.engine.claim()
        result=dict(id="9",role="assistant",text="最终通知",created_at=self.now.isoformat(),
                    submission_id=job["id"],settled=True)
        self.assertFalse(self.engine.accept_native_result("owner",cid,result))
        self.engine.finish(job,"unknown",error="已受理，连接中断")
        self.assertTrue(self.engine.accept_native_result("owner",cid,result))
        first=self.store.request("owner","lost")["dispatches"][0]
        self.assertEqual((first["status"],first["result"]),("completed","最终通知"))
        self.assertTrue(self.engine.accept_native_result("owner",cid,result))
        self.assertIsNone(self.engine.claim())
        again=self.store.request("owner","lost")["dispatches"][0]
        self.assertEqual(first,again)
        items=self.store.timeline("owner",cid)["items"]
        final,=(r for r in items if r.get("result_seq"))
        self.assertEqual(final["native_row_id"],"9")
        with self.store.tx() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM attempts").fetchone()[0],1)

    def _failed_turn(self, reason):
        from native_sync import NativeHistoryWatcher
        self.row("failed-turn","测试")
        cid=next(iter(self.engine.native_bindings("owner")))
        self.engine.submit("owner","failure",cid,"消息")
        job=self.engine.claim()
        self.backend.history=lambda *a:dict(rows=[],cursor=None,has_more=False)
        with closing(sqlite3.connect(self.homes["owner"]/"state.db")) as db, db:
            db.execute("""CREATE TABLE session_admissions(seq INTEGER PRIMARY KEY, admission_id TEXT,
                       target_session_id TEXT, request_id TEXT,status TEXT,outcome TEXT)""")
            db.execute("INSERT INTO session_admissions VALUES(1,?,'failed-turn',?,'terminal','failed')",
                       ("receipt",job["id"]))
            proof={"result":{"failure_reason":reason, "failed":True,"error":"never show provider data"}}
            db.execute("INSERT INTO state_meta VALUES('gateway.admission.result.v1.receipt',?)",(json.dumps(proof),))
        with self.store.tx(True) as db:
            db.execute("INSERT INTO hermes_proofs VALUES (?,?,?,?,?,?,?,NULL,NULL)",
                       ("owner",job["id"],cid,"digest","epoch",0,"receipt"))
        return cid,job,NativeHistoryWatcher(self.engine)

    def test_authenticated_failure_releases_only_matching_uncertain_attempt(self):
        from native_sync import settled_rows
        cid,job,watcher=self._failed_turn("billing")
        self.engine.finish(job,"unknown",error="未收到回执")
        entry,=settled_rows(self.homes["owner"],{"failed-turn":cid},set())
        self.assertEqual(entry,(cid,"receipt",{"submission_id":job["id"],"failure_code":"insufficient_quota"}))
        for account,session,receipt in [("other",cid,"receipt"),("owner","wrong","receipt"),("owner",cid,"foreign")]:
            self.engine.accept_native_failure(account,session,receipt,entry[2])
        self.assertEqual(self.store.request("owner","failure")["dispatches"][0]["status"],"unknown")
        watcher.poll("owner")
        watcher.poll("owner")
        d=self.store.request("owner","failure")["dispatches"][0]
        self.assertEqual((d["status"],d["result"],d["error_code"]),("failed",None,"insufficient_quota"))
        self.assertNotIn("never show",d["error"])
        self.assertIsNone(self.engine.claim())
        self.assertFalse(next(c for c in self.store.open("owner")["conversations"] if c["id"]==cid)["unread"])
        with self.store.tx() as db:
            self.assertEqual(db.execute("SELECT count(1) FROM attempts").fetchone()[0],1)

    def test_orphaned_admission_advances_only_the_following_turn(self):
        from hermes_backend import completed, TurnFailed
        from native_sync import settled_rows
        cid,job,watcher=self._failed_turn("billing")
        # The conversation can contain an older billing failure. The new
        # interrupted turn has its own admission, not a provider rejection.
        self.engine.finish(job,"unknown",error="连接已断开")
        self.engine.submit("owner","following",cid,"后续消息")
        with closing(sqlite3.connect(self.homes["owner"]/"state.db")) as db, db:
            db.execute("UPDATE session_admissions SET status='pending',outcome='interrupted'")
            db.commit()
            watcher.poll("owner")
            self.assertIsNone(self.engine.claim())
            db.execute("UPDATE session_admissions SET status='terminal',outcome='unknown'")
            db.commit()
            watcher.poll("owner")
            self.assertIsNone(self.engine.claim())
            db.execute("UPDATE session_admissions SET outcome='interrupted'")
            for content in ('{', '{"result":{"completed":true}}',
                            '{"result":{"persisted_turn":{"final_assistant_row_id":5}}}'):
                db.execute("UPDATE state_meta SET value=? WHERE key='gateway.admission.result.v1.receipt'",(content,))
                db.commit()
                watcher.poll("owner")
                self.assertIsNone(self.engine.claim())
            db.execute("UPDATE state_meta SET value=? WHERE key='gateway.admission.result.v1.receipt'",
                       ('{"result":{"interrupted":true,"completed":false}}',))
            for outcome in ("cancelled","canceled","aborted","interrupted"):
                db.execute("UPDATE session_admissions SET outcome=?",(outcome,))
                db.commit()
                entry,=settled_rows(self.homes["owner"],{"failed-turn":cid},set())
                self.assertEqual(entry,(cid,"receipt",{"submission_id":job["id"],"failure_code":"turn_interrupted"}))
        self.engine.accept_native_failure("owner",cid,"other",entry[2])
        self.assertIsNone(self.engine.claim())
        watcher.poll("owner")
        watcher.poll("owner")
        previous=self.store.request("owner","failure")["dispatches"][0]
        self.assertEqual((previous["status"],previous["error_code"]),("failed","turn_interrupted"))
        self.assertNotIn("额度",previous["error"])
        self.assertIn("中断",previous["error"])
        self.assertEqual(self.engine.claim()["request_id"],"following")
        self.assertIsNone(self.engine.claim())
        with self.store.tx() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM attempts").fetchone()[0],2)
        with self.assertRaisesRegex(TurnFailed,"已中断"):
            completed([{"type":"message.complete","admission_id":"receipt",
                        "payload":{"status":"interrupted","failure_reason":"billing"}}],"receipt")

    def test_watcher_releases_live_worker_without_waiting_for_missing_failed_frame(self):
        import asyncio
        from hermes_backend import TurnFailed
        cid,job,watcher=self._failed_turn("rate_limit")
        watcher.poll("owner")
        self.assertEqual(self.store.request("owner","failure")["dispatches"][0]["status"],"running")
        class NoEvent:
            notifications=[]
            async def call(_,method,**params):
                self.assertEqual(method,"session.events.since")
                return {"events":[]}
        with self.assertRaisesRegex(TurnFailed,"过于频繁"):
            asyncio.run(self.backend._observe(NoEvent(),"owner","failed-turn",job["id"],"receipt","epoch",0,0))
        self.engine.finish(job,"unknown",error="模拟连接丢失")
        watcher.poll("owner")
        self.assertEqual(self.store.request("owner","failure")["dispatches"][0]["error_code"],"rate_limit_exceeded")

    def test_old_502_receipt_does_not_claim_quota_exhaustion(self):
        cid,job,watcher=self._failed_turn("server_error")
        self.engine.finish(job,"unknown",error="未收到回执")
        watcher.poll("owner")
        d=self.store.request("owner","failure")["dispatches"][0]
        self.assertEqual(d["error_code"],"model_unavailable")
        self.assertNotIn("额度",d["error"])
        self.assertEqual(self.store.timeline("owner",cid)["items"][-1]["dispatch"]["status"],"failed")

    def test_out_of_band_settlement_does_not_commit_an_incomplete_reset(self):
        cid=self.store.register_existing("owner","topic","历史会话")["id"]
        original=dict(id="old",role="user",text="旧记录",created_at=self.now.isoformat())
        self.store.apply_history("owner",cid,[original],"end")
        source=self.store.timeline("owner",cid)["items"][0]["id"]
        self.store.apply_history("owner",cid,[],"first",reset=True,final=False)
        reply=dict(id="final",role="assistant",text="新答复",created_at=self.now.isoformat(),
                   submission_id="native",settled=True)
        self.engine.accept_native_result("owner",cid,reply)
        self.assertEqual(self.store.histories("owner")[0][2],"first")
        self.assertEqual(self.store.source("owner",source)["text"],"旧记录")
        self.store.apply_history("owner",cid,[original,reply],"second")
        self.assertEqual(self.store.source("owner",source)["text"],"旧记录")
        self.assertEqual(len(self.store.timeline("owner",cid)["items"]),2)
