import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from store import Store


class JournalCompatibility(unittest.TestCase):
    def test_host_sqlite_uses_rollback_journal(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(sqlite3,"sqlite_version_info",(3,46,1)):
            store=Store(Path(tmp)/"state.sqlite")
            with store.tx() as db:
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0],"delete")
