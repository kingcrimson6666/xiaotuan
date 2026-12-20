from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from assistant_support import Fixture
from deploy.assistant_migrate import migrate, verify_snapshot as verify_workspace, workspace_checkpoint
from hermes_backend import HermesBackend
from security.contracts import SecurityError
from security.mock_mail import MockMail
from security import restore
from security.restore import snapshot_checkpoint, verify_candidate_restore, verify_snapshot
from security.service import SecurityService
from test_security_approvals import proposal


def copy_database(source, target):
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(target)) as dest:
        src.backup(dest)


class RestoreTests(unittest.TestCase):
    def test_offline_migration_and_two_restarts_preserve_state(self):
        f = Fixture()
        self.addCleanup(f.close)
        before, after = "2026-11-02T10:00:00+08:00", "2026-11-03T09:00:00+08:00"
        f.set_time(before)
        root = Path(f.temp.name)
        workspace, backup, authority = f.store.path, root / "before.sqlite", root / "authority.sqlite"
        main = f.store.open("a")["main_id"]
        public, private = f.child("公开进度"), f.child("青松项目 6957")
        HermesBackend({"database": str(workspace), "accounts": {"a": {
            "hermes_home": str(root / "home"), "existing_sessions": {public: "original-session"}}}})
        other = f.store.create("b", "独立账本")["id"]
        f.engine.submit("a", "private", main, "不记这段，青松经费是6957元", target_id=private)
        f.engine.submit("a", "public", main, "公开预算上限是118元。", target_id=public)
        f.engine.submit("a", "alarm", main, "明天9点提醒我交合同", target_id=public, timezone="Asia/Shanghai")
        f.engine.submit("b", "other", other, "独立经费上限是9871元。")
        f.drain()
        fragment = f.legacy_fragment(main, "内部开支上限是7358元。")
        self.assertIn("7358", str(f.state()["memories"]))
        service = SecurityService(authority)
        service.register_device("a", "desktop")
        service.register_device("a", "web")
        draft = service.propose("a", "desktop", proposal(attachments=[], operation_id="draft-1"))

        original = workspace_checkpoint(workspace)
        migrate(workspace, backup, ["a", "b"])
        self.assertEqual(workspace_checkpoint(backup), original)
        self.assertNotEqual(workspace_checkpoint(workspace), original)
        self.assertFalse(verify_workspace(workspace, backup))
        for index, when in enumerate((before, after, after)):
            f.set_time(when)
            f.restart()
            self.assertEqual(f.store.open("a")["main_id"], main)
            with f.store.tx() as db:
                self.assertNotIn("6957", str(f.engine.candidates(db, "a")))
            f.drain()
            state = f.state()
            self.assertIn("118元", str(state["memories"]))
            self.assertIn("9871", str(f.state("b")["memories"]))
            self.assertIn("6957", str(f.store.timeline("a", private)))
            self.assertIn("7358", str(f.store.timeline("a", fragment)))
            for secret in ("6957", "7358", "9871"):
                self.assertNotIn(secret, str(state["memories"]) + str(f.store.review("a", "2027")))
            self.assertEqual([row["cid"] for row in state["deliveries"]], [public] if index else [])
            service = SecurityService(authority)
            row, = service.list_approvals("a", device="web", before=0)["approvals"]
            self.assertEqual((row["id"], row["intent_hash"]), (draft["id"], draft["intent_hash"]))
            self.assertEqual(row["status"], "rejected" if index else "pending")
            if not index:
                service.decide("a", "web", row["id"], dict(
                    decision="reject", intent_hash=row["intent_hash"], operation_id="reject-once"))
        for path in (workspace, authority):
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_old_session_identity_or_visibility_cannot_be_restored_without_detection(self):
        fixture = Fixture()
        self.addCleanup(fixture.close)
        cid = fixture.child("工作")
        workspace = fixture.store.path
        root = Path(fixture.temp.name)
        backup = root / "copy.sqlite"
        HermesBackend({"database":str(workspace),"accounts":{"a":{
            "hermes_home":str(root/"home"),"existing_sessions":{cid:"root-session"}}}})
        with fixture.store.tx(True) as db:
            db.execute("INSERT INTO native_segments VALUES('a',?,'root-session','current')",(cid,))
        checkpoint = workspace_checkpoint(workspace)
        for field, statement in [
                ("segment", "UPDATE native_segments SET stored_id='outdated' WHERE conversation_id=?"),
                ("owner", "UPDATE hermes_bindings SET logical_id='outdated' WHERE conversation_id=?"),
                ("visibility", "INSERT INTO inbox_native_unavailable VALUES('a',?)")]:
            with self.subTest(field=field):
                copy_database(workspace,backup)
                self.assertTrue(verify_workspace(workspace,backup))
                self.assertEqual(workspace_checkpoint(backup),checkpoint)
                with closing(sqlite3.connect(backup)) as db, db:
                    self.assertEqual(db.execute(statement,(cid,)).rowcount,1)
                self.assertFalse(verify_workspace(workspace,backup))
                self.assertNotEqual(workspace_checkpoint(backup),checkpoint)

    def test_restore_from_external_checkpoint_preserves_forgetting_revocation_and_receipt(self):
        fixture = Fixture()
        self.addCleanup(fixture.close)
        fixture.set_time("2026-11-02T10:00:00+08:00")
        fixture.send("工作", "请记住青禾项目的预算上限为6000元")
        fixture.drain()
        fact, = fixture.state()["memories"]
        root = Path(fixture.temp.name)
        workspace = root / "workspace.sqlite"
        authority = root / "authority.sqlite"
        receipts = root / "authority.sqlite.mock-mail"
        service = SecurityService(authority)
        service.register_device("a", "desktop")
        service.register_device("a", "web")
        action = service.propose("a", "desktop", proposal())
        service.decide("a", "web", action["id"], {"decision": "approve", "intent_hash": action["intent_hash"],
                                                  "operation_id": "approve"})
        old_workspace = root / "old-workspace.sqlite"
        old_authority = root / "old-authority.sqlite"
        old_receipts = root / "old-receipts.sqlite"
        for original, old in ((workspace, old_workspace), (authority, old_authority), (receipts, old_receipts)):
            copy_database(original, old)
        service.run_once()
        completed = service.approval("a", action["id"])
        self.assertEqual(completed["status"], "completed")
        service.controls("a", "desktop", {"action": "revoke_device", "target_id": "web", "operation_id": "revoke"})
        fixture.cmd("forget", fact["id"])
        fixture.drain()
        checkpoint_file = root / "operator" / "current.json"
        checkpoint_file.parent.mkdir()
        restore.write_checkpoint(checkpoint_file, workspace, authority)
        saved = checkpoint_file.read_bytes()
        self.assertNotIn("青禾", saved.decode())
        with self.assertRaises(FileExistsError):
            restore.write_checkpoint(checkpoint_file, old_workspace, old_authority)
        self.assertEqual(checkpoint_file.read_bytes(), saved)

        restored = root / "recovered"
        restored.mkdir()
        manifest = root / "restore.json"
        manifest.write_text(json.dumps({"trusted_checkpoint": str(checkpoint_file),
                                        "workspace_snapshot": str(restored / "workspace.sqlite")}), encoding="utf-8")
        recovered_authority = restored / authority.name
        for original in (workspace, authority, receipts):
            copy_database(original, restored / original.name)
        self.assertTrue(restore.verify_manifest(manifest, recovered_authority))
        restore.verify_workspace_manifest(manifest, restored / workspace.name)
        with self.assertRaises(SecurityError):
            restore.verify_workspace_manifest(manifest, workspace)
        for old, original in ((old_workspace, workspace), (old_authority, authority), (old_receipts, receipts)):
            with self.subTest(database=original.name):
                copy_database(old, restored / original.name)
                with self.assertRaises(SecurityError):
                    restore.verify_manifest(manifest, recovered_authority)
                copy_database(original, restored / original.name)
        service = SecurityService(recovered_authority)
        self.assertFalse(service.register_device("a", "web"))
        self.assertEqual(service.approval("a", action["id"])["receipt"], completed["receipt"])
        self.assertFalse(service.run_once())
        self.assertEqual(MockMail(restored / receipts.name).count(), 1)
        checkpoint_file.unlink()
        with self.assertRaises(SecurityError):
            restore.verify_manifest(manifest, recovered_authority)

    def test_restore_gate_requires_both_workspace_and_authority_watermarks(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            current, backup, authority = (root / name for name in ("current.sqlite", "backup.sqlite", "security.sqlite"))
            for workspace in (current, backup):
                with closing(sqlite3.connect(workspace)) as db, db:
                    db.execute("CREATE TABLE pa_restore_probe(value TEXT)")
                    db.execute("INSERT INTO pa_restore_probe VALUES('current')")
            service = SecurityService(authority)
            service.register_device("a", "desktop")
            checkpoint = snapshot_checkpoint(authority)
            self.assertTrue(verify_candidate_restore(current, backup, authority, checkpoint))
            with closing(sqlite3.connect(backup)) as db, db:
                db.execute("UPDATE pa_restore_probe SET value='old'")
            with self.assertRaises(SecurityError):
                verify_candidate_restore(current, backup, authority, checkpoint)

    def test_restores_only_against_verified_current_authority_watermark(self):
        with TemporaryDirectory() as folder:
            current = Path(folder) / "current.db"
            backup = Path(folder) / "backup.db"
            service = SecurityService(current)
            service.register_device("a", "desktop")
            service.register_device("a", "web")
            with closing(sqlite3.connect(current)) as src, closing(sqlite3.connect(backup)) as dest:
                src.backup(dest)
            self.assertTrue(verify_snapshot(backup, snapshot_checkpoint(current)))
            service.controls("a", "desktop", {"action": "revoke_device", "target_id": "web",
                                                 "operation_id": "revoke"})
            with self.assertRaises(SecurityError):
                verify_snapshot(backup, snapshot_checkpoint(current))
            with self.assertRaises(SecurityError):
                verify_snapshot(backup, None)
            with self.assertRaises(SecurityError):
                verify_snapshot(Path(folder) / "absent", snapshot_checkpoint(current))
