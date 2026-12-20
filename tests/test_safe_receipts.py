import concurrent.futures
from contextlib import closing
import os
from pathlib import Path
import socket
import sqlite3
import tempfile
import threading
import unittest
from uuid import uuid4

from security.contracts import SecurityError
from security.deliveries import CAPTURE
from security.grant_server import Client,dispatch
from security.peer_rpc import serve,call
from security.service import SecurityService
from security.trial_sink import Capture
from test_safe_outlook import report


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.p=Path(t.name)
        self.sink=Capture(self.p/"received.db","a")
        self.socket=self.p/"receiver.sock"

    def configure(self,adapter):
        self.s=SecurityService(self.p/"policy.db",tools=True,deliveries={CAPTURE:adapter},
                               detector=lambda *_:"allow")
        self.s.register_device("a","desk")
        self.s.register_device("a","web")
        self.f=report(self.s)
        self.proposal={"connector":CAPTURE,"report_id":self.f["id"],"operation_id":"report-action"}

    def approve(self,p):
        self.s.decide("a","web",p["id"],dict(decision="approve",operation_id=uuid4().hex,
                      intent_hash=p["intent_hash"],confirm_connector=CAPTURE))

    def count(self):
        with closing(sqlite3.connect(self.sink.path)) as db:
            return db.execute("SELECT count(*) FROM receipts").fetchone()[0]

    def test_recover_after_capture_but_before_ack(self):
        class Lost(Capture):
            def submit(self,*a):
                super().submit(*a)
                raise TimeoutError()
        self.configure(Lost(self.sink.path,"a"))
        p=self.s.propose("a","desk",self.proposal)
        self.approve(p)
        self.s.run_once()
        self.assertEqual(self.s.approval("a",p["id"])["status"],"unknown")
        self.s.run_once()
        self.assertEqual(self.s.approval("a",p["id"])["status"],"completed")
        self.assertEqual(self.count(),1)

    @unittest.skipUnless(hasattr(socket,"SO_PEERCRED"),"Linux peer credentials")
    def test_live_uds_boundary_and_concurrent_twenty_decisions(self):
        with serve(self.socket,{os.getuid()},lambda req:dispatch(self.sink,req)) as server:
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                self.configure(Client(self.socket))
                p=self.s.propose("a","desk",self.proposal)
                with self.assertRaises(SecurityError):
                    call(self.socket,{"operation":"begin","device":"desk","account":"a"})
                with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                    list(pool.map(self.approve,[p]*20))
                    list(pool.map(lambda _:self.s.run_once(),range(20)))
                self.assertEqual(self.count(),1)
                self.assertEqual(self.s.approval("a",p["id"])["status"],"completed")
            finally:
                server.shutdown()
                thread.join(3)

    def test_no_replay_to_original_mock_when_adapter_removed(self):
        self.configure(self.sink)
        p=self.s.propose("a","desk",self.proposal)
        self.approve(p)
        old=SecurityService(self.p/"policy.db")
        old.run_once()
        self.assertEqual(old.approval("a",p["id"])["status"],"invalidated")
        self.assertEqual(self.count(),0)
