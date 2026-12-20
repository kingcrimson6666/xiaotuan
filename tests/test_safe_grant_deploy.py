"""Offline credential owner deployment checks. Does not make a provider request."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from security.grant_server import configure


@unittest.skipUnless(os.name=="posix", "requires Linux file ownership and mode checks")
class TrialPreflight(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.base=Path(self.t.name).resolve()
        self.state=self.base/"vault"
        self.state.mkdir(mode=0o700)
        self.guard=self.base/"retained"
        self.guard.mkdir(mode=0o700)
        self.settings=dict(account="a",client_id=str(uuid4()),mailbox="synthetic-pa@outlook.com",
                           allow_send=False)
        (self.base/"key").write_bytes(os.urandom(32))
        previous=os.umask(0o077)
        self.addCleanup(os.umask,previous)

    def load(self,gate=False):
        (self.base/"config").write_text(json.dumps(dict(self.settings,allow_send=gate)))
        return configure(self.state,self.base,self.guard)

    def test_first_start_cannot_be_armed(self):
        for value in (True,"yes",1,None):
            with self.assertRaises(ValueError):
                self.load(value)
        self.assertEqual(list(self.state.iterdir()),[])
        service=self.load()
        self.assertFalse(service.allow_send)
        self.assertFalse(self.load(True).public("a")["can_send"])

    def test_cannot_lose_or_replace_consumption_history(self):
        self.load()
        journal=self.state/"consumed.db"
        moved=self.base/"previous"
        journal.rename(moved)
        with self.assertRaises(ValueError):
            self.load()
        self.assertFalse(journal.exists())
        journal.symlink_to(moved)
        with self.assertRaises(ValueError):
            self.load(True)
        journal.unlink()
        os.link(moved,journal)
        with self.assertRaises(ValueError):
            self.load()
        moved.unlink()
        journal.chmod(0o644)
        with self.assertRaises(ValueError):
            self.load()

    def test_checkpoint_must_be_private_separate_and_persistent(self):
        from security.contracts import SecurityError
        service=self.load()
        with self.assertRaises(ValueError):
            configure(self.state,self.base,self.state)
        nested=self.state/"nested"
        nested.mkdir(mode=0o700)
        with self.assertRaises(ValueError):
            configure(self.state,self.base,nested)
        self.guard.chmod(0o755)
        with self.assertRaises(ValueError):
            self.load()
        self.guard.chmod(0o700)
        check=self.guard/"checkpoint.db"
        check.chmod(0o640)
        with self.assertRaises(ValueError):
            self.load()
        check.unlink()
        with self.assertRaises(SecurityError):
            service.public("a")
        for armed in (False, True):
            with self.assertRaises(ValueError):
                self.load(armed)
            self.assertFalse(check.exists())

    def test_checkpoint_cannot_be_mixed_between_two_installations(self):
        from security.contracts import SecurityError
        self.load()
        first=self.guard
        self.guard=self.base/"other-checkpoint"
        self.state=self.base/"other-state"
        self.guard.mkdir(mode=0o700)
        self.state.mkdir(mode=0o700)
        self.load()
        self.guard=first
        with self.assertRaises(SecurityError):
            self.load(True)

    def test_unrelated_database_cannot_replace_the_journal(self):
        from security.contracts import SecurityError
        import sqlite3
        self.load()
        unrelated=self.state/"consumed.db"
        unrelated.unlink()
        db=sqlite3.connect(unrelated)
        db.execute("CREATE TABLE unrelated(x TEXT)")
        db.close()
        original=unrelated.read_bytes()
        with self.assertRaises(SecurityError):
            self.load(True)
        self.assertEqual(original,unrelated.read_bytes())

    def test_empty_state_and_wrong_directory_denied(self):
        self.load()
        self.state.chmod(0o750)
        with self.assertRaises(ValueError):
            self.load()
        self.state.chmod(0o700)
        (self.state/"grant.db").write_bytes(b"")
        with self.assertRaises(ValueError):
            self.load(True)
