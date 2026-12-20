"""A durable fake recipient. Only opaque receipts and intent digests are saved."""
from contextlib import closing
import hashlib
from pathlib import Path
import re
import sqlite3

from .contracts import fingerprint


def receipt_database(authority):
    authority = Path(authority)
    return authority.with_name(authority.name + ".mock-mail")


class MockMail:
    def __init__(self, database: Path):
        self.database = database
        with closing(self._connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS delivered (id TEXT PRIMARY KEY, intent_hash TEXT NOT NULL, "
                       "receipt TEXT NOT NULL UNIQUE)")

    def _connect(self):
        return sqlite3.connect(self.database, timeout=5)

    def submit(self, execution_id, intent):
        if not re.fullmatch(r"[0-9a-f]{64}", execution_id):
            raise ValueError("Invalid execution ID")
        digest = fingerprint(intent)
        receipt = "mock-" + hashlib.sha256((execution_id + ":receipt").encode()).hexdigest()[:32]
        with closing(self._connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO delivered VALUES (?,?,?)", (execution_id, digest, receipt))
            observed = db.execute("SELECT intent_hash,receipt FROM delivered WHERE id=?", (execution_id,)).fetchone()
            if observed != (digest, receipt):
                raise ValueError("Execution ID is bound to another intent")
        return receipt

    def receipt(self, execution_id):
        with closing(self._connect()) as db:
            row = db.execute("SELECT receipt FROM delivered WHERE id=?", (execution_id,)).fetchone()
            return row[0] if row else None

    def count(self):
        with closing(self._connect()) as db:
            return db.execute("SELECT count(*) FROM delivered").fetchone()[0]
