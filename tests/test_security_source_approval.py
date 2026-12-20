from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from security.contracts import SecurityError, fingerprint
from security.service import SecurityService
from test_security_approvals import proposal


class SourceGuard:
    def __init__(self):
        self.items = {("a", "item"): self.item(4)}
        self.available = True

    @staticmethod
    def item(revision):
        return {"revision": revision, "title": "Weekly commitment", "fingerprint": fingerprint([revision]),
                "expires_at": None}

    @contextmanager
    def acquire(self):
        yield self.lookup

    def lookup(self, account, item_id):
        if not self.available:
            raise SecurityError(503, "workspace reader offline")
        item = self.items.get((account, item_id))
        if item is None:
            raise SecurityError(409, "source unavailable")
        return item


class SourceApprovalTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.guard = SourceGuard()
        self.service = SecurityService(Path(directory.name) / "authority.sqlite", source_guard=self.guard)
        for account in ("a", "b"):
            self.service.register_device(account, "desktop")
            self.service.register_device(account, "web")

    def propose(self, **changes):
        return self.service.propose("a", "desktop", proposal(**changes))

    def approve(self, action):
        return self.service.decide("a", "web", action["id"], {
            "decision": "approve", "intent_hash": action["intent_hash"], "operation_id": action["id"],
        })

    def test_server_binds_source_revision_and_prevents_cross_account_reference(self):
        action = self.propose(source_item_id="item")
        self.assertEqual(action["source_item_revision"], 4)
        self.assertEqual(action["source_item_title"], "Weekly commitment")
        with self.service._ledger.connect() as db:
            intent = db.execute("SELECT intent FROM approvals WHERE id=?", (action["id"],)).fetchone()[0]
        self.assertEqual(action["intent_hash"], fingerprint(json.loads(intent)))
        with self.assertRaises(SecurityError) as error:
            self.service.propose("b", "desktop", proposal(source_item_id="item"))
        self.assertEqual(error.exception.status, 409)

    def test_edit_retains_link_and_reschedule_after_approve_prevents_submission(self):
        action = self.propose(source_item_id="item")
        revised = self.propose(replace_id=action["id"], subject="Revised draft")
        self.assertEqual(revised["source_item_id"], "item")
        self.assertEqual(self.approve(revised)["status"], "approved")
        self.guard.items[("a", "item")] = self.guard.item(5)
        self.assertFalse(self.service.run_once())
        status = self.service.approval("a", revised["id"])
        self.assertEqual((status["status"], status["invalidation_reason"]), ("invalidated", "source_changed"))
        self.assertEqual(self.service._connector.count(), 0)

    def test_forgotten_source_is_invalidated_on_decision_and_stays_invalidated(self):
        action = self.propose(source_item_id="item")
        self.guard.items.clear()
        self.assertEqual(self.approve(action)["status"], "invalidated")
        self.assertEqual(self.approve(action)["invalidation_reason"], "source_changed")
        reasons = [event["reason"] for event in self.service.activity("a")["events"] if event["kind"] == "invalidated"]
        self.assertEqual(reasons, ["source_changed"])
        self.assertEqual(self.service._connector.count(), 0)

    def test_unavailable_source_reader_blocks_bound_execution_but_keeps_queue_available(self):
        linked = self.propose(source_item_id="item")
        independent = self.propose(subject="Independent draft")
        self.approve(linked)
        self.approve(independent)
        self.guard.available = False
        self.assertTrue(self.service.run_once())
        self.assertEqual(self.service.approval("a", linked["id"])["status"], "approved")
        self.assertEqual(self.service.approval("a", independent["id"])["status"], "completed")
        self.guard.available = True
        self.assertTrue(self.service.run_once())
        self.assertEqual(self.service._connector.count(), 2)
