"""Synthetic offline recovery challenges. No privileged systemd operation."""
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from deploy import recovery_check as check

SOCKET = "public.socket"
PROVIDER = "public@.service"
DB = "db.service"
APP = "app.service"
GUARD = "prepare.service"
POLICY = {"active": [SOCKET, APP, DB, GUARD], "on_demand": [PROVIDER],
          "providers": {SOCKET: PROVIDER},
          "after": {SOCKET: [APP], APP: [DB], DB: [GUARD], GUARD: []}}


class RecoveryCheck(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.units = self.root / "units"
        self.units.mkdir()
        self.files = {}
        for name in (*POLICY["active"], PROVIDER, f"{APP}.d/60-app.conf"):
            path = self.units / name
            path.parent.mkdir(exist_ok=True)
            path.write_text("[Unit]\nDescription=" + name, encoding="utf-8")
            path.chmod(0o600)
            self.files[name] = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        (self.root / "manifest.json").write_text(json.dumps(self.files))
        (self.root / "plan.json").write_text(json.dumps(POLICY))

    def test_cold_snapshot_and_no_shell(self):
        with mock.patch("subprocess.Popen", side_effect=AssertionError):
            self.assertEqual(check.check_snapshot(self.root), {
                "files": 6, "units": 5, "active": 4, "on_demand": 1, "levels": [1, 1, 1, 1]})
        self.assertEqual(check.start_order(POLICY), [[GUARD], [DB], [APP], [SOCKET]])

    def test_any_missing_file_including_dormant_provider_fails(self):
        for name in self.files:
            src = self.units / name
            with self.subTest(name=name):
                saved = src.read_bytes()
                src.unlink()
                with self.assertRaises(check.CheckFailed):
                    check.check_snapshot(self.root)
                src.write_bytes(saved)
                src.chmod(0o600)
        self.assertEqual(check.check_snapshot(self.root)["files"], 6)

    def test_hash_drift_and_unlisted_dropin_fail(self):
        extra = self.units / (APP + ".d/90-other.conf")
        extra.write_bytes(b"")
        with self.assertRaises(check.CheckFailed):
            check.check_snapshot(self.root)
        extra.unlink()
        (self.units / DB).write_text("different")
        with self.assertRaises(check.CheckFailed):
            check.check_snapshot(self.root)

    def test_bad_plan_or_cycle_fails(self):
        for action in (lambda p: p["after"][GUARD].append(SOCKET),
                       lambda p: p["after"][APP].append("gone.service"),
                       lambda p: p["active"].append(PROVIDER),
                       lambda p: p["providers"].clear(),
                       lambda p: p["providers"].update({SOCKET: "absent.service"}),
                       lambda p: p["on_demand"].clear(),
                       lambda p: p["after"].pop(GUARD),
                       lambda p: p["after"][DB].append("../db.service")):
            data = copy.deepcopy(POLICY)
            action(data)
            with self.assertRaises(check.CheckFailed):
                check.start_order(data)

    def test_duplicate_keys_and_incomplete_manifests_fail(self):
        (self.root / "manifest.json").write_text('{"a": {}, "a": {}}')
        with self.assertRaisesRegex(check.CheckFailed, "repeated JSON"):
            check.check_snapshot(self.root)
        del self.files[PROVIDER]
        (self.root / "manifest.json").write_text(json.dumps(self.files))
        with self.assertRaises(check.CheckFailed):
            check.check_snapshot(self.root)

    def test_service_and_socket_states(self):
        statuses = {name: dict(ActiveState="active", NeedDaemonReload="no", MainPID="2000",
                               Type="simple", SubState="running") for name in POLICY["active"]}
        statuses[GUARD].update(Type="oneshot", SubState="exited", MainPID="0", Result="success")
        statuses[SOCKET].update(SubState="listening", MainPID="0")
        self.assertEqual(check.readiness(POLICY, statuses), {})
        statuses[APP]["MainPID"] = "0"
        statuses[GUARD]["Result"] = "exit-code"
        statuses[SOCKET]["SubState"] = "dead"
        del statuses[DB]
        self.assertEqual(check.readiness(POLICY, statuses), {
            "missing_process": 1, "bad_oneshot": 1, "not_listening": 1, "not_active_or_stale": 1})

    def test_backup_is_read_only_and_self_contained(self):
        path = self.root / "copy.db"
        db = sqlite3.connect(path)
        try:
            db.executescript("CREATE TABLE parent(id INTEGER PRIMARY KEY);"
                             "CREATE TABLE child(pid INTEGER REFERENCES parent(id));")
        finally:
            db.close()
        before = path.read_bytes()
        self.assertTrue(check.check_backup(path, ["parent", "child"]))
        self.assertEqual(before, path.read_bytes())
        with self.assertRaisesRegex(check.CheckFailed, "missing tables"):
            check.check_backup(path, ["absent"])
        wal = self.root / "copy.db-wal"
        wal.touch()
        with self.assertRaisesRegex(check.CheckFailed, "still in use"):
            check.check_backup(path)
        wal.unlink()
        db = sqlite3.connect(path)
        try:
            db.execute("INSERT INTO child VALUES (32)")
            db.commit()
        finally:
            db.close()
        with self.assertRaisesRegex(check.CheckFailed, "broken references"):
            check.check_backup(path)
        path.write_bytes(b"invalid")
        with self.assertRaises(sqlite3.Error):
            check.check_backup(path)
