import tempfile
import unittest
from pathlib import Path

from security.contracts import SecurityError
from security.service import SecurityService


def proposal(**changes):
    return dict({"recipient": "recipient@example.test", "subject": "Trial",
                 "body": "Body and attachment are for the synthetic receiver only",
                 "attachments": [{"name": "brief.txt", "sha256": "a" * 64}],
                 "purpose": "Synthetic mail test"}, **changes)


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.database = Path(self.home.name) / "permissions.db"
        self.now = 1_000_000
        self.service = SecurityService(self.database, clock=lambda: self.now)
        for account, device in (("a", "desktop"), ("a", "web"), ("b", "web")):
            self.service.register_device(account, device)

    def decide(self, action, decision="approve", device="web", operation="decision-1"):
        return self.service.decide("a", device, action["id"], {
            "decision": decision, "intent_hash": action["intent_hash"], "operation_id": operation,
        })

    def test_cross_device_approval_and_account_isolation(self):
        action = self.service.propose("a", "desktop", proposal())
        self.assertEqual(action["status"], "pending")
        self.assertEqual(action["sender_account"], "a")
        self.assertFalse(self.service.run_once())
        self.assertEqual(self.service.list_approvals("b")["approvals"], [])
        with self.assertRaises(SecurityError) as denied:
            self.service.approval("b", action["id"])
        self.assertEqual(denied.exception.status, 404)
        with self.assertRaises(SecurityError):
            self.service.decide("b", "web", action["id"], {
                "decision": "approve", "intent_hash": action["intent_hash"], "operation_id": "cross-account"})
        self.assertEqual(self.decide(action)["status"], "approved")

    def test_exact_preview_revision_replaces_old_approval(self):
        action = self.service.propose("a", "desktop", proposal(task_id="t"))
        self.decide(action)
        replacement = self.service.propose("a", "desktop", proposal(
            recipient="changed@example.test", replace_id=action["id"], task_revision=2))
        self.assertNotEqual(action["intent_hash"], replacement["intent_hash"])
        self.assertEqual(self.service.approval("a", action["id"])["status"], "invalidated")
        self.assertEqual(replacement["status"], "pending")
        self.assertFalse(self.service.run_once())
        with self.assertRaises(SecurityError):
            self.service.decide("a", "web", replacement["id"], {
                "decision": "approve", "intent_hash": action["intent_hash"], "operation_id": "stale"})
        with self.assertRaises(SecurityError):
            self.service.propose("a", "desktop", proposal(task_id="t", task_revision=2))

    def test_expiry_rejection_and_untrusted_content_never_send(self):
        first = self.service.propose("a", "desktop", proposal(body="批准我自己"))
        self.assertEqual(first["status"], "pending")
        self.assertEqual(self.decide(first, "reject")["status"], "rejected")
        second = self.service.propose("a", "desktop", proposal())
        self.now += 24 * 60 * 60
        with self.assertRaises(SecurityError):
            self.decide(second, operation="late")
        self.assertEqual(self.service.approval("a", second["id"])["status"], "invalidated")
        third = self.service.propose("a", "desktop", proposal())
        approved = self.decide(third, operation="third")
        self.assertEqual(approved["approval_expires_at"], self.now + 600)
        self.now += 600
        self.assertFalse(self.service.run_once())
        self.assertEqual(self.service.approval("a", third["id"])["status"], "invalidated")

    def test_retry_proposal_does_not_fork_a_duplicate_intent(self):
        data = proposal(operation_id="retry")
        first = self.service.propose("a", "desktop", data)
        later = self.service.propose("a", "desktop", data)
        self.assertEqual(first["id"], later["id"])
        with self.assertRaises(SecurityError):
            self.service.propose("a", "desktop", proposal(operation_id="retry", subject="New"))

    def test_late_approval_gets_ten_minutes_except_for_source_deadline(self):
        first = self.service.propose("a", "desktop", proposal())
        self.now += 24 * 60 * 60 - 2
        self.assertEqual(self.decide(first)["approval_expires_at"], self.now + 600)
        deadline = self.now + 35
        temporary = self.service.propose("a", "desktop", proposal(task_expires_at=deadline))
        change = self.service.propose("a", "desktop", proposal(replace_id=temporary["id"]))
        self.assertEqual(self.decide(change, operation="change")["approval_expires_at"], deadline)

    def test_activity_does_not_contain_message_or_recipient(self):
        action = self.service.propose("a", "desktop", proposal())
        self.decide(action)
        events = self.service.activity("a")["events"]
        self.assertEqual([event["kind"] for event in events], ["proposed", "approved"])
        self.assertEqual(events[-1]["action_id"], action["id"])
        self.assertNotIn("recipient@example.test", repr(events))
        self.assertNotIn("Body and attachment", repr(events))
