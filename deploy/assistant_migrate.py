"""Offline, additive migration. Refuse unsafe automatic restores."""
from contextlib import closing
from hashlib import sha256
from itertools import zip_longest
from pathlib import Path
import argparse, os, sqlite3, sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from assistant.service import Assistant
from store import Store

def _read(path):
    return sqlite3.connect(Path(path).resolve(strict=True).as_uri()+"?mode=ro",uri=True)

def _check(db):
    if db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
        raise RuntimeError("账本或外键检查失败")

def _protected(db):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    protected = {"records", "inbox_results", "inbox_reads", "events"}
    # The server verifies restore manifests before opening or upgrading the workspace.
    # Preserve the old digest for pre-upgrade snapshots. Once segments exist, all
    # three inputs to bound_conversation must move together on restore.
    if "native_segments" in tables:
        protected.update(("native_segments", "hermes_bindings", "inbox_native_unavailable"))
    return sorted(name for name in tables if name.startswith("pa_") or name in protected)

def _rows(db, name):
    return db.execute('SELECT * FROM "' + name.replace('"', '""') + '" ORDER BY rowid')

def workspace_checkpoint(path):
    """Digest the same protected tables as the existing offline privacy check."""
    from security.contracts import fingerprint

    with closing(_read(path)) as db:
        db.execute("BEGIN")
        _check(db)
        digest = sha256()
        for name in _protected(db):
            digest.update(fingerprint(["table", name]).encode("ascii"))
            for row in _rows(db, name):
                digest.update(fingerprint(["row", row]).encode("ascii"))
        return digest.hexdigest()

def migrate(path,backup,accounts):
    path=Path(path).resolve(strict=True)
    backup=Path(backup)
    if not accounts:
        raise ValueError("必须指定测试账号")
    with closing(_read(path)) as src:
        _check(src)
        if not set(accounts).issubset({r[0] for r in src.execute("SELECT DISTINCT account FROM conversations")}):
            raise ValueError("账号缺少原始会话")
        os.close(os.open(backup,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600))
        with closing(sqlite3.connect(backup)) as dst:
            src.backup(dst)
            _check(dst)
    Assistant(Store(path),accounts)
    with closing(_read(path)) as db:
        _check(db)

def verify_snapshot(current,snapshot):
    """A conservative gate only. Never replace the live file."""
    with closing(_read(current)) as db,closing(_read(snapshot)) as prior:
        db.execute("BEGIN")
        prior.execute("BEGIN")
        _check(db)
        _check(prior)
        # Any differing privacy, consent or delivery state blocks an automatic restore.
        names=_protected(db)
        if names!=_protected(prior):
            return False
        for name in names:
            if any(a!=b for a,b in zip_longest(_rows(db,name),_rows(prior,name))):
                return False
    return True

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("database",type=Path)
    parser.add_argument("backup",type=Path)
    parser.add_argument("--account",action="append",required=True)
    args=parser.parse_args()
    migrate(args.database,args.backup,args.account)
    print("迁移及完整性检查通过。未自动恢复旧快照。")
