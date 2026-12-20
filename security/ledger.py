"""Isolated SQLite authority and audit ledger."""
from contextlib import contextmanager
import sqlite3

from .contracts import SecurityError


SCHEMA = """
CREATE TABLE IF NOT EXISTS authority(
 account TEXT PRIMARY KEY, paused INTEGER NOT NULL DEFAULT 0, connector_enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS devices(
 account TEXT NOT NULL, device TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
 PRIMARY KEY (account,device), FOREIGN KEY (account) REFERENCES authority(account)
);
CREATE TABLE IF NOT EXISTS approvals(
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, account TEXT NOT NULL,
 proposer TEXT NOT NULL, reviewer TEXT, task_id TEXT NOT NULL, task_revision INTEGER NOT NULL,
 intent TEXT NOT NULL, intent_hash TEXT NOT NULL, status TEXT NOT NULL, expires_at REAL NOT NULL,
 approval_expires_at REAL, execution_id TEXT UNIQUE, submitted_at REAL, receipt TEXT,
 FOREIGN KEY (account,proposer) REFERENCES devices(account,device),
 FOREIGN KEY (account,reviewer) REFERENCES devices(account,device),
 UNIQUE(account,task_id,task_revision)
);
CREATE TABLE IF NOT EXISTS operations(
 account TEXT NOT NULL, device TEXT NOT NULL, id TEXT NOT NULL, fingerprint TEXT NOT NULL,
 result TEXT NOT NULL, PRIMARY KEY (account,device,id)
);
CREATE TABLE IF NOT EXISTS audit(
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, device TEXT,
 kind TEXT NOT NULL, action_id TEXT, execution_id TEXT, at REAL NOT NULL, reason TEXT
);
CREATE INDEX IF NOT EXISTS approvals_work ON approvals(status,sequence);
CREATE INDEX IF NOT EXISTS approvals_owner ON approvals(account,sequence);
CREATE INDEX IF NOT EXISTS pending_owner ON approvals(account,sequence) WHERE status='pending';
CREATE INDEX IF NOT EXISTS audit_owner ON audit(account,sequence);
CREATE INDEX IF NOT EXISTS invalidation_by_action ON audit(account,action_id,sequence) WHERE kind='invalidated';
"""


class Ledger:
    def __init__(self, database):
        self.database = database
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.database, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()


def approval(db, account, action_id):
    row = db.execute("SELECT * FROM approvals WHERE account=? AND id=?", (account, action_id)).fetchone()
    if row is None:
        raise SecurityError(404, "审批记录不存在")
    return row


def audit(db, account, kind, now, *, device=None, action_id=None, execution_id=None, reason=None):
    db.execute("INSERT INTO audit(account,device,kind,action_id,execution_id,at,reason) VALUES(?,?,?,?,?,?,?)",
               (account, device, kind, action_id, execution_id, now, reason))
