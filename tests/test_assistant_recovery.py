import unittest
from pathlib import Path
from assistant_support import Fixture
from deploy.assistant_migrate import migrate, verify_snapshot


class RecoveryTest(unittest.TestCase):
    def test_copy_before_cutover_and_no_stale_restore(self):
        f=Fixture()
        self.addCleanup(f.close)
        f.set_time("2026-11-02T10:00:00+08:00")
        f.send("偏好","我住在杭州。")
        f.send("待交付","明天上午九点提醒我交预算。")
        f.drain()
        db=f.store.path
        base=Path(f.temp.name)
        first=base/"first.db"
        later=base/"later.db"
        migrate(db,first,["a","b"])
        self.assertTrue(verify_snapshot(db,first))
        with self.assertRaises(FileExistsError):
            migrate(db,first,["a"])
        fact=next(m for m in f.state()["memories"] if "杭州" in m["text"])
        f.cmd("forget",fact["id"])
        f.cmd("stop",f.state()["items"][0]["id"])
        self.assertFalse(verify_snapshot(db,first))
        migrate(db,later,["a","b"])
        self.assertTrue(verify_snapshot(db,later))
        f.restart()
        f.drain()
        self.assertFalse(f.active_triggers())
        self.assertFalse(any("杭州" in x["text"] for x in f.state()["memories"]))

    def test_reject_missing_path(self):
        with self.assertRaises(FileNotFoundError):
            migrate(Path("no-such-ledger.sqlite"),Path("no-such-backup.sqlite"),["a"])
