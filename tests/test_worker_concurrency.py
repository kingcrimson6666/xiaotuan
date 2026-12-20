import secrets
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict
from pathlib import Path

from engine import Engine
from store import Store


class WorkerConcurrencyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "ledger.sqlite")
        self.main = self.store.open("owner")["main_id"]
        self.a = self.store.create("owner", "合同")["id"]
        self.b = self.store.create("owner", "读书")["id"]
        self.started = threading.Event()
        self.release = threading.Event()
        self.turns = defaultdict(list)
        self.answer = "合同批次 " + secrets.token_hex(8)

    def run_turn(self, account, target, submission, text):
        history = self.turns[target]
        if text == "准备合同":
            self.started.set()
            if not self.release.wait(10):
                raise TimeoutError("test did not release first turn")
            answer = self.answer
        elif text == "复述刚才的批次":
            answer = history[-1][1]
        else:
            answer = "读书完成"
        history.append((text, answer))
        return answer

    def start_service(self, **options):
        class Backend:
            run = staticmethod(self.run_turn)

        def router(text, candidates):
            if text == "继续":
                return [{"action": "clarify", "text": text}]
            target = self.b if text == "读书" else self.a
            return [{"action": "existing", "text": text, "target": target}]

        service = Engine(self.store, Backend(), router=router, **options)
        self.addCleanup(service.stop)
        self.addCleanup(self.release.set)
        service.start()
        return service

    def wait_status(self, rid, status):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            request = self.store.request("owner", rid)
            if request["dispatches"] and request["dispatches"][0]["status"] == status:
                return request["dispatches"][0]
            time.sleep(.01)
        self.fail(f"{rid} did not reach {status}: {request}")

    def test_default_progresses_on_b_while_a_runs_and_followup_uses_a_history(self):
        service = self.start_service()
        def send(rid, text):
            return service.submit("owner", rid, self.main, text)

        send("first", "准备合同")
        self.assertTrue(self.started.wait(4))
        send("unresolved", "继续")
        send("independent", "读书")
        send("followup", "复述刚才的批次")
        self.wait_status("unresolved", "clarify")
        independent = self.wait_status("independent", "completed")
        self.assertEqual((independent["target_id"], independent["result"]), (self.b, "读书完成"))
        self.wait_status("followup", "queued")

        self.release.set()
        followup = self.wait_status("followup", "completed")
        self.assertEqual((followup["target_id"], followup["result"]), (self.a, self.answer))
        self.assertEqual(self.turns[self.a], [("准备合同", self.answer), ("复述刚才的批次", self.answer)])
        self.assertEqual(self.turns[self.b], [("读书", "读书完成")])
        self.assertEqual(self.store.request("owner", "unresolved")["dispatches"][0]["status"], "clarify")

    def test_configured_single_worker_serializes_independent_targets(self):
        service = self.start_service(workers=1)
        self.assertEqual(service.workers, 1)
        service.submit("owner", "first", self.main, "准备合同")
        self.assertTrue(self.started.wait(4))
        service.submit("owner", "independent", self.main, "读书")
        self.wait_status("independent", "queued")
        self.release.set()
        self.wait_status("independent", "completed")

    def test_main_admits_messages_while_native_directory_refresh_is_blocked(self):
        service = self.start_service()
        def refresh(store, account):
            self.started.set()
            if not self.release.wait(2):
                raise TimeoutError("directory refresh blocked admission")
            return {}
        service.backend.native_bindings = refresh
        service.submit("owner", "first", self.main, "读书")
        self.assertTrue(self.started.wait(4))
        second = service.submit("owner", "next", self.main, "继续")
        self.assertEqual(second["status"], "accepted")
        self.release.set()
        self.wait_status("first", "completed")
        self.wait_status("next", "clarify")

    def test_open_existing_workspace_reads_the_committed_snapshot_during_write(self):
        first = self.store.open("owner")
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.store.tx(True) as db:
                self.store.new_conv(db,"owner","尚未提交",self.main)
                read = pool.submit(self.store.open,"owner")
                self.assertEqual(read.result(timeout=1),first)
        self.assertIn("尚未提交", str(self.store.open("owner")["conversations"]))
