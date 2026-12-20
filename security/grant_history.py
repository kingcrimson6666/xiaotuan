"""Keep Outlook consumption and revocations bound to an independently retained checkpoint.

Only this trial's credential owner has write access. This detects restoration of the
state directory without its latest checkpoint, not a rollback of the entire VM.
"""
from contextlib import closing, contextmanager
import sqlite3
from uuid import uuid4

from .contracts import SecurityError, fingerprint


_FROZEN = "邮箱凭据与独立核对记录不符，已暂停连接和外发"
_SCHEMA = (
    "CREATE TABLE main.revocations(ref TEXT PRIMARY KEY, at REAL NOT NULL)",
    """CREATE TABLE main.attempts(execution TEXT PRIMARY KEY, ref TEXT NOT NULL UNIQUE,
       digest TEXT NOT NULL, started REAL NOT NULL, accepted INTEGER NOT NULL DEFAULT 0)""",
    "CREATE TABLE main.identities(binding TEXT PRIMARY KEY,subject_hash TEXT NOT NULL)",
    """CREATE TRIGGER main.one_mail_per_trial BEFORE INSERT ON attempts
       WHEN EXISTS (SELECT 1 FROM attempts)
       BEGIN SELECT RAISE(ABORT,'trial mail consumed'); END""",
    "CREATE TABLE main.installation(id TEXT PRIMARY KEY)",
    "CREATE TABLE secrets.installation(id TEXT PRIMARY KEY)",
    "CREATE TABLE secrets.credentials(binding TEXT PRIMARY KEY,ref TEXT UNIQUE NOT NULL,encrypted BLOB NOT NULL)",
    "CREATE TABLE trusted.watermark(id INTEGER PRIMARY KEY CHECK (id=1), digest TEXT NOT NULL)",
)


class GrantHistory:
    def __init__(self, directory, checkpoint, binding):
        self.journal = directory / "consumed.db"
        self.store = directory / "grant.db"
        self.watermark = checkpoint / "checkpoint.db"
        self.binding = binding
        present = sum(p.exists() for p in (self.store, self.journal, self.watermark))
        if present not in (0, 3):
            raise SecurityError(503, _FROZEN)
        with self.open(create=not present) as db:
            for schema in ("main", "secrets", "trusted"):
                if db.execute(f"PRAGMA {schema}.quick_check").fetchall() != [("ok",)]:
                    raise SecurityError(503, _FROZEN)
            db.execute("SELECT binding,ref,encrypted FROM secrets.credentials LIMIT 0")

    def _digest(self, db):
        # Token refresh and key rotation are deliberately outside this digest.
        # Restored token ciphertext remains subject to the latest revocations.
        return fingerprint([
            "pa-outlook-trial-v1", self.binding,
            db.execute("SELECT id FROM main.installation ORDER BY id").fetchall(),
            db.execute("SELECT id FROM secrets.installation ORDER BY id").fetchall(),
            db.execute("SELECT type,name,sql FROM main.sqlite_schema ORDER BY type,name").fetchall(),
            db.execute("SELECT binding,subject_hash FROM main.identities ORDER BY binding").fetchall(),
            db.execute("SELECT ref,at FROM main.revocations ORDER BY ref").fetchall(),
            db.execute("SELECT execution,ref,digest,started,accepted FROM main.attempts ORDER BY execution").fetchall(),
        ])

    @contextmanager
    def open(self, *, write=False, create=False):
        # URI mode=rw avoids silently re-creating a missing file during operation.
        def uri(path):
            return path.absolute().as_uri() + ("?mode=rwc" if create else "?mode=rw")
        try:
            with closing(sqlite3.connect(uri(self.journal), uri=True, timeout=3)) as db, db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("ATTACH DATABASE ? AS secrets", (uri(self.store),))
                db.execute("ATTACH DATABASE ? AS trusted", (uri(self.watermark),))
                # SQLite multi-file commits require disk-backed rollback journals.
                for schema in ("main", "secrets", "trusted"):
                    if db.execute(f"PRAGMA {schema}.journal_mode").fetchone() != ("delete",):
                        raise SecurityError(503, _FROZEN)
                    db.execute(f"PRAGMA {schema}.synchronous=FULL")
                db.execute("PRAGMA secure_delete=ON")
                if not (write or create):
                    db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN IMMEDIATE" if write or create else "BEGIN")
                if create:
                    for statement in _SCHEMA:
                        db.execute(statement)
                    install = uuid4().hex
                    db.execute("INSERT INTO main.installation VALUES(?)", (install,))
                    db.execute("INSERT INTO secrets.installation VALUES(?)", (install,))
                elif db.execute("SELECT id,digest FROM trusted.watermark").fetchall() != [(1, self._digest(db))]:
                    raise SecurityError(503, _FROZEN)
                yield db
                if write or create:
                    db.execute("INSERT OR REPLACE INTO trusted.watermark VALUES(1,?)", (self._digest(db),))
        except (sqlite3.Error, OSError) as exc:
            raise SecurityError(503, _FROZEN) from exc
