import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from assistant import items, memory
from assistant.service import Assistant
from security.contracts import SecurityError
from security.source_guard import SourceGuard, create_server, read_task_snapshot
from store import Store


class WorkspaceSourceTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.directory = Path(home.name)
        self.path = self.directory / "workspace.db"
        self.store = Store(self.path)
        self.assistant = Assistant(self.store, ("a", "b"))
        self.at = "2026-03-01T12:00:00+00:00"
        with self.store.tx(True) as db:
            self.sources = {}
            for account in ("a", "b"):
                cid = self.store.main(db, account)
                request_id = "same-request"
                db.execute("INSERT INTO requests VALUES(?,?,?,?,?,?,?)",
                           (account, request_id, cid, "", "[]", "UTC", self.at))
                source = self.store.record(db, account, cid, request_id, None, "user",
                                           "Record containing private source evidence", self.at, evidence=True)
                self.sources[account] = source
                item = {"id": "same-task", "title": f"Task {account}", "revision": 3, "status": "active",
                        "expires_at": "2026-03-02T12:00:00+00:00", "cid": cid, "source_id": source,
                        "sources": [source], "draft": "Private workspace draft"}
                db.execute("INSERT INTO pa_items VALUES(?,?,?,?,?)",
                           (account, item["id"], json.dumps(item), None, 3))
                db.execute("INSERT INTO pa_item_edges VALUES(?,?,?)", (account, source, item["id"]))

    def lookup(self, account="a"):
        with self.store.tx() as db:
            return read_task_snapshot(db, account, "same-task")

    def test_snapshot_exposes_only_account_owned_version_title_and_deadline(self):
        first = self.lookup("a")
        second = self.lookup("b")
        self.assertEqual(set(first), {"title", "revision", "expires_at", "fingerprint"})
        self.assertEqual(first["title"], "Task a")
        self.assertEqual(first["revision"], 3)
        self.assertEqual(first["expires_at"], 1772452800)
        self.assertEqual(second["title"], "Task b")
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])
        with self.assertRaises(SecurityError) as absent:
            self.lookup("c")
        self.assertEqual(absent.exception.status, 409)

    def test_task_edit_and_source_edit_each_change_the_snapshot(self):
        original = self.lookup()
        with self.store.tx(True) as db:
            db.execute("UPDATE pa_items SET revision=4,body=json_set(body,'$.revision',4,'$.due_at',?) WHERE account='a'",
                       ("2026-03-02T11:00:00+00:00",))
        revised = self.lookup()
        self.assertEqual(revised["revision"], 4)
        self.assertNotEqual(original["fingerprint"], revised["fingerprint"])
        with self.store.tx(True) as db:
            db.execute("UPDATE records SET text='Corrected source text' WHERE account='a' AND id=?",
                       (self.sources["a"],))
        self.assertNotEqual(self.lookup()["fingerprint"], revised["fingerprint"])

    def test_forgotten_aliased_source_invalidates_even_when_item_row_remains(self):
        with self.store.tx(True) as db:
            sid = self.sources["a"]
            cid = self.store.main(db, "a")
            memory.ingest(db, "a", cid, sid, "user", "Record containing private source evidence", self.at)
            memory.alias(db, "a", sid, "old-alias")
            db.execute("UPDATE pa_items SET body=json_set(body,'$.source_id','old-alias','$.sources',json_array('old-alias'))"
                       " WHERE account='a'")
            db.execute("UPDATE pa_item_edges SET source='old-alias' WHERE account='a'")
        self.assertEqual(self.lookup()["revision"], 3)
        with self.store.tx(True) as db:
            memory.invalidate(db, "a", self.sources["a"])
        with self.assertRaises(SecurityError) as forgotten:
            self.lookup()
        self.assertEqual(forgotten.exception.status, 409)
        self.assertEqual(self.lookup("b")["revision"], 3)

    def test_unavailable_source_and_paused_task_denied(self):
        self.lookup()
        with self.store.tx(True) as db:
            db.execute("UPDATE records SET evidence=0 WHERE account='a' AND id=?", (self.sources["a"],))
        with self.assertRaises(SecurityError) as unavailable:
            self.lookup()
        self.assertEqual(unavailable.exception.status, 409)
        with self.store.tx(True) as db:
            db.execute("UPDATE records SET evidence=1 WHERE account='a' AND id=?", (self.sources["a"],))
            db.execute("UPDATE pa_items SET body=json_set(body,'$.status','paused') WHERE account='a'")
        with self.assertRaises(SecurityError) as paused:
            self.lookup()
        self.assertEqual(paused.exception.status, 409)

    def test_native_receipt_requires_committed_workspace_provenance(self):
        with self.store.tx(True) as db:
            sid = self.sources["a"]
            cid = self.store.main(db, "a")
            db.execute("UPDATE records SET evidence=0,kind='native_receipt' WHERE account='a' AND id=?", (sid,))
            db.execute("INSERT INTO pa_native VALUES(?,?,?,?)", ("a", cid, "native-submission", sid))
        self.assertEqual(self.lookup()["revision"], 3)
        with self.store.tx(True) as db:
            db.execute("DELETE FROM pa_native WHERE account='a' AND sid=?", (sid,))
        with self.assertRaises(SecurityError) as unavailable:
            self.lookup()
        self.assertEqual(unavailable.exception.status, 409)

    def test_reported_offline_material_blocks_linked_capture(self):
        with self.store.tx(True) as db:
            db.execute("DELETE FROM pa_items WHERE account='a'")
            cid = self.store.main(db, "a")
            text = "我答应小林在周五 15 点的评审前把繁星预算给她。帮我跟进，提前一天上午 9 点提醒，先整理一份草稿。"
            sid = self.store.record(db, "a", cid, "same-request", None, "user", text, self.at, evidence=True)
            items.ingest(db, "a", cid, sid, "user", text, self.at)
            created = next(item for item in items.listing(db, "a", self.at) if item["source_id"] == sid)
            self.assertEqual(read_task_snapshot(db, "a", created["id"])["revision"], created["revision"])
            items.prepare_failed(db, "a", created["id"], created["revision"], "offline", self.at)
        with self.store.tx() as db, self.assertRaises(SecurityError) as offline:
            read_task_snapshot(db, "a", created["id"])
        self.assertEqual(offline.exception.status, 409)
        with self.store.tx(True) as db:
            for action in ("pause", "resume"):
                items.command(db, "a", action, created["id"], {}, self.at)
        with self.store.tx() as db, self.assertRaises(SecurityError):
            read_task_snapshot(db, "a", created["id"])
        with self.store.tx(True) as db:
            quote = "收到了繁星预算的报价 2300 元。"
            sid = self.store.record(db, "a", cid, "same-request", None, "user", quote, self.at, evidence=True)
            items.ingest(db, "a", cid, sid, "user", quote, self.at)
        with self.store.tx() as db:
            self.assertGreater(read_task_snapshot(db, "a", created["id"])["revision"], created["revision"])

    @unittest.skipUnless(sys.platform == "linux", "Linux peer IDs and flock")
    def test_broker_holds_workspace_write_fence_until_guard_context_exits(self):
        import threading

        lock_path = self.directory / "source-fence"
        lock_path.touch(mode=0o440)
        endpoint = self.directory / "sources.sock"
        # A temporary fence is owned by the test runner. Production requires root ownership.
        with mock.patch("security.source_guard.FENCE_OWNER_UID", os.geteuid()):
            self.store = Store(self.path, source_fence=lock_path)
            server = create_server(endpoint, os.geteuid(), self.path)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            fence = SourceGuard(endpoint, lock_path, os.geteuid())
            waiting = threading.Event()
            committed = threading.Event()

            def change():
                waiting.set()
                with self.store.tx(True) as db:
                    items.forget(db, "a", self.sources["a"])
                committed.set()

            writer = threading.Thread(target=change, daemon=True)
            with fence.acquire() as lookup:
                self.assertEqual(lookup("a", "same-task")["revision"], 3)
                writer.start()
                self.assertTrue(waiting.wait(1))
                self.assertFalse(committed.wait(0.1))
                self.assertEqual(lookup("a", "same-task")["revision"], 3)
            self.assertTrue(committed.wait(1))
            writer.join(1)
            with fence.acquire() as lookup, self.assertRaises(SecurityError) as forgotten:
                lookup("a", "same-task")
            self.assertEqual(forgotten.exception.status, 409)

    @unittest.skipUnless(sys.platform == "linux", "Linux peer IDs and flock")
    def test_broker_rejects_a_different_fence_and_unbound_product_writes(self):
        import threading

        correct_lock = self.directory / "correct-fence"
        other_lock = self.directory / "other-fence"
        correct_lock.touch(mode=0o440)
        other_lock.touch(mode=0o440)
        endpoint = self.directory / "sources.sock"
        with mock.patch("security.source_guard.FENCE_OWNER_UID", os.geteuid()):
            Store(self.path, source_fence=correct_lock)
            with self.assertRaises(SecurityError) as unbound:
                with self.store.tx(True):
                    self.fail("previously started writer entered a bound workspace")
            self.assertEqual(unbound.exception.status, 503)
            server = create_server(endpoint, os.geteuid(), self.path)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            incorrect = SourceGuard(endpoint, other_lock, os.geteuid())
            with incorrect.acquire() as lookup, self.assertRaises(SecurityError) as unavailable:
                lookup("a", "same-task")
            self.assertEqual(unavailable.exception.status, 503)
