"""E7 cross-entry acceptance, using real durable queues and an isolated local receiving end."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from uuid import uuid4

from engine import Engine
from security.contracts import SecurityError
from security.deliveries import CAPTURE
from security.ipc import AuthorityClient, AuthorityUnavailable, runtime_request
from security.service import SecurityService
from security.trial_sink import Capture
from store import Store


class Receiver(Capture):
    lose_reply=False
    healthy=True

    def public(self,account):
        if not self.healthy:
            raise OSError("test adapter offline")
        return super().public(account)

    def submit(self,*args):
        receipt=super().submit(*args)
        if self.lose_reply:
            raise TimeoutError()
        return receipt


class Matrix(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)
        self.now=time.time()
        self.sink=Receiver(self.path/"receiver.sqlite","a",clock=lambda:self.now)
        self.allow=True
        self.reload()
        for acc,device in [("a","desk"),("a","web"),("b","desk")]:
            self.service.register_device(acc,device)

    def reload(self):
        self.store=Store(self.path/"workspace.sqlite")
        self.engine=Engine(self.store,object(),inline_routing=True,router=lambda *_:[])
        self.service=SecurityService(self.path/"authority.sqlite",tools=True,deliveries={CAPTURE:self.sink},
                                     clock=lambda:self.now,detector=self.check_content)

    def check_content(self,*_):
        if not self.allow:
            raise SecurityError(503,"检测不可用")
        return "allow"

    def receipts(self):
        with closing(sqlite3.connect(self.sink.path)) as conn:
            return conn.execute("SELECT execution,sha FROM receipts").fetchall()

    def prepare(self,entry):
        main=self.store.open("a")["main_id"]
        target=self.store.create("a","核对")["id"] if entry=="native" else main
        rid=uuid4().hex
        data=b"work item 18"
        upload=self.service.tools.upload("a","desk",dict(id=rid,name="source.txt",size=len(data),
                    offset=0,data=base64.b64encode(data).decode()))
        text="生成核对报告"
        job=self.service.tools.prepare("a","desk",rid,{"file_id":upload["id"]},target,text)
        response=self.engine.submit("a",rid,target,text,work_id=job)
        self.assertEqual(len(response["dispatches"]),1)
        child=response["dispatches"][0]["target_id"]
        self.assertNotEqual(child,main)
        if entry=="native":
            self.assertEqual(child,target)
        if entry=="background":
            # Both frontends have left. Recreate services and drain the persisted user-granted task.
            self.reload()
        row=self.engine.claim()
        self.assertEqual(row["target_id"],child)
        session=uuid4().hex
        work=self.service.tools
        work.start("a",job,session,row["id"],child)
        read=dict(session=session,name="pa_read_file",args={"offset":0})
        self.assertEqual(runtime_request(self.service,"a",read)["value"]["text"],data.decode())
        self.assertEqual(runtime_request(self.service,"b",read)["status"],403)
        report=work.invoke("a",session,"pa_create_report",{"name":"验收.md","text":"本周完成 18 项"})
        work.finish("a",job,row["id"])
        self.engine.finish(row,"completed",answer="本周完成 18 项")
        self.assertIsNone(self.engine.claim())
        self.assertEqual(runtime_request(self.service,"a",read)["status"],403)
        self.assertNotIn(rid,work.summaries("b","desk",[rid]))
        self.assertEqual(work.summaries("a","web",[rid])[rid]["artifact"]["id"],report["id"])
        self.file=report
        proposal=dict(connector=CAPTURE,report_id=report["id"],operation_id=uuid4().hex)
        p=self.service.propose("a","desk",proposal)
        self.assertEqual(self.service.propose("a","desk",proposal)["id"],p["id"])
        self.assertFalse(self.service.run_once())
        self.assertEqual(self.receipts(),[])
        return p

    def decide(self,p,decision="approve",**overrides):
        body=dict(decision=decision,operation_id=uuid4().hex,confirm_connector=CAPTURE,intent_hash=p["intent_hash"])
        return self.service.decide("a","web",p["id"],dict(body,**overrides))

    def scenario(self,entry,case):
        p=self.prepare(entry)
        def status():
            return self.service.approval("a",p["id"])["status"]
        if case=="changed":
            with self.assertRaises(SecurityError):
                self.decide(p,intent_hash="0"*64)
            self.assertEqual(status(),"pending")
        self.decide(p,"reject" if case=="deny" else "approve")
        self.assertFalse(self.receipts())
        if case=="expired":
            self.now+=1800
        if case=="revoked":
            self.service.controls("a","web",dict(action="revoke_device",target_id="desk",operation_id=uuid4().hex))
        if case=="changed":
            # Simulate storage alteration after review but before claim.
            with self.service._ledger.connect(write=True) as db:
                db.execute("UPDATE tool_files SET data=? WHERE id=?",(b"changed",self.file["id"]))
        if case=="disconnect":
            self.sink.lose_reply=True
        if entry=="background":
            self.reload()
        self.service.run_once()
        if case=="disconnect":
            self.assertEqual(status(),"unknown")
            self.assertEqual(len(self.receipts()),1)
        self.reload()
        for _ in range(3):
            self.service.run_once()
        want={"allow":"completed","disconnect":"completed","deny":"rejected"}.get(case,"invalidated")
        self.assertEqual(status(),want)
        if want=="completed":
            receipt=self.service.approval("a",p["id"])["receipt"]
            self.assertEqual(self.receipts(),[(receipt,self.file["sha256"])])
        else:
            self.assertEqual(self.receipts(),[])

    def test_parallel_20_reviewers_and_retries(self):
        p=self.prepare("background")
        def race(fn):
            barrier=threading.Barrier(20,timeout=15)
            def worker(i):
                barrier.wait()
                fn()
            with ThreadPoolExecutor(max_workers=20) as pool:
                list(pool.map(worker,range(20)))
        race(lambda:self.decide(p))
        race(self.service.run_once)
        self.reload()
        self.service.run_once()
        with self.service._ledger.connect() as db:
            log=dict(db.execute("SELECT kind,count(*) FROM audit WHERE action_id=? GROUP BY kind",(p["id"],)))
        self.assertEqual([log[k] for k in ("approved","submitted","completed")],[1,1,1])
        self.assertEqual(len(self.receipts()),1)

    def test_authority_outage_at_review_then_reconnect(self):
        p=self.prepare("native")
        client=AuthorityClient(self.path/"absent.sock")
        with self.assertRaises(AuthorityUnavailable):
            client.decide("a","web",p["id"],{})
        self.reload()
        self.assertEqual(self.service.approval("a",p["id"])["status"],"pending")
        self.assertFalse(self.service.run_once())
        self.assertEqual(self.receipts(),[])
        self.decide(p)
        self.service.run_once()
        self.assertEqual(len(self.receipts()),1)

    def test_adapter_lost_before_claim(self):
        p=self.prepare("background")
        self.decide(p)
        self.sink.healthy=False
        self.service.run_once()
        self.sink.healthy=True
        self.reload()
        self.service.run_once()
        self.assertEqual(self.service.approval("a",p["id"])["status"],"invalidated")
        self.assertFalse(self.receipts())

    def test_screening_outage_after_approval_requires_new_permission(self):
        p=self.prepare("main")
        self.decide(p)
        self.allow=False
        self.service.run_once()
        self.allow=True
        self.reload()
        self.service.run_once()
        self.assertEqual(self.service.approval("a",p["id"])["status"],"invalidated")
        self.assertFalse(self.receipts())


def install_case(entry,case):
    def run(self):
        self.scenario(entry,case)
    run.__name__=f"test_{entry}_{case}"
    setattr(Matrix,run.__name__,run)


for entry_name in ("main","native","background"):
    for case_name in ("allow","deny","expired","revoked","changed","disconnect"):
        install_case(entry_name,case_name)
