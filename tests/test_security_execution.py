from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
import unittest
from pathlib import Path

from security.contracts import SecurityError
from security.mock_mail import MockMail
from security.service import SecurityService
from test_security_approvals import proposal


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.home = TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        root = Path(self.home.name)
        self.db = root / "authority.sqlite"
        self.sink = MockMail(root / "mock.sqlite")
        self.now = 10_000
        self.service = self.restart()
        self.service.register_device("a", "desktop")
        self.service.register_device("a", "web")

    def restart(self, connector=None):
        return SecurityService(self.db, clock=lambda: self.now, connector=connector or self.sink)

    def approve(self, action):
        return self.service.decide("a", "web", action["id"], {
            "decision": "approve", "intent_hash": action["intent_hash"], "operation_id": action["id"],
        })

    def test_concurrent_approvals_and_workers_have_at_most_one_effect(self):
        action = self.service.propose("a", "desktop", proposal())
        with ThreadPoolExecutor(max_workers=10) as pool:
            list(pool.map(lambda _: self.approve(action), range(20)))
            list(pool.map(lambda _: self.restart().run_once(), range(20)))
        self.assertEqual(self.sink.count(), 1)
        result = self.service.approval("a", action["id"])
        self.assertEqual(result["status"], "completed")
        self.assertIsNotNone(result["receipt"])

    def test_revoked_device_cannot_return_and_its_pending_approval_cannot_execute(self):
        action = self.service.propose("a", "desktop", proposal())
        self.approve(action)
        self.service.controls("a", "desktop", {"action": "revoke_device", "target_id": "web",
                                                 "operation_id": "revoke"})
        restarted = self.restart()
        self.assertFalse(restarted.register_device("a", "web"))
        self.assertFalse(restarted.device_active("a", "web"))
        self.assertFalse(restarted.run_once())
        self.assertEqual(self.sink.count(), 0)
        with self.assertRaises(SecurityError):
            self.approve(action)

    def test_pause_resume_cannot_resurrect_consumable_old_approval(self):
        action = self.service.propose("a", "desktop", proposal())
        self.approve(action)
        self.service.controls("a", "desktop", {"action": "pause", "operation_id": "p"})
        self.service.controls("a", "desktop", {"action": "resume", "operation_id": "r"})
        self.assertFalse(self.restart().run_once())
        self.assertEqual(self.service.approval("a", action["id"])["status"], "invalidated")

    def test_lost_reply_is_reconciled_without_resend(self):
        sink = self.sink

        class LostReply:
            def submit(self, execution_id, intent):
                sink.submit(execution_id, intent)
                raise TimeoutError()

            def receipt(self, execution_id):
                return None

        action = self.service.propose("a", "desktop", proposal())
        self.approve(action)
        self.assertTrue(self.restart(LostReply()).run_once())
        self.assertEqual(self.service.approval("a", action["id"])["status"], "unknown")
        self.assertEqual(self.sink.count(), 1)
        self.assertTrue(self.restart().run_once())
        self.assertEqual(self.service.approval("a", action["id"])["status"], "completed")
        self.assertFalse(self.restart().run_once())
        self.assertEqual(self.sink.count(), 1)

    def test_unverifiable_commit_is_never_retried_automatically(self):
        class MissingReply:
            def submit(self, execution_id, intent):
                raise ConnectionError()

            def receipt(self, execution_id):
                return None

        action = self.service.propose("a", "desktop", proposal())
        self.approve(action)
        self.assertTrue(self.restart(MissingReply()).run_once())
        self.assertFalse(self.restart().run_once())
        self.assertEqual(self.service.approval("a", action["id"])["status"], "unknown")
        self.assertEqual(self.sink.count(), 0)

    def test_ten_lost_reply_injections_never_repeat_external_effects(self):
        sink = self.sink

        class LostReply:
            def submit(self, execution_id, intent):
                sink.submit(execution_id, intent)
                raise TimeoutError()

            def receipt(self, execution_id):
                return None

        actions = [self.approve(self.service.propose("a", "desktop", proposal())) for _ in range(10)]
        for _ in range(10):
            self.assertTrue(self.restart(LostReply()).run_once())
        self.assertEqual(self.sink.count(), 10)
        self.assertTrue(self.restart().run_once())
        self.assertFalse(self.restart().run_once())
        self.assertEqual(self.sink.count(), 10)
        self.assertTrue(all(self.service.approval("a", action["id"])["status"] == "completed" for action in actions))

    def test_revocation_after_submit_does_not_claim_the_effect_was_prevented(self):
        sink, authority = self.sink, self.service

        class RevokedDuringDelivery:
            def submit(self, execution_id, intent):
                receipt = sink.submit(execution_id, intent)
                authority.controls("a", "desktop", {"action": "revoke_connector", "operation_id": "revoke"})
                return receipt

            def receipt(self, execution_id):
                return sink.receipt(execution_id)

        action = self.service.propose("a", "desktop", proposal())
        self.approve(action)
        self.assertTrue(self.restart(RevokedDuringDelivery()).run_once())
        self.assertEqual(self.service.approval("a", action["id"])["status"], "completed")
        self.assertEqual(sink.count(), 1)
        with self.assertRaises(SecurityError):
            self.service.propose("a", "desktop", proposal())

    def test_worker_disappearing_after_submit_preserves_receipt_across_restart(self):
        sink = self.sink

        class WorkerCrash(BaseException):
            pass

        class ExitingWorker:
            def submit(self, execution_id, intent):
                sink.submit(execution_id, intent)
                raise WorkerCrash()

            def receipt(self, execution_id):
                return sink.receipt(execution_id)

        action = self.service.propose("a", "desktop", proposal())
        self.approve(action)
        with self.assertRaises(WorkerCrash):
            self.restart(ExitingWorker()).run_once()
        self.assertEqual(self.service.approval("a", action["id"])["status"], "submitted")
        self.assertFalse(self.restart().run_once())
        self.now += 31
        self.assertTrue(self.restart().run_once())
        self.assertEqual(self.service.approval("a", action["id"])["status"], "completed")
        self.assertEqual(sink.count(), 1)
