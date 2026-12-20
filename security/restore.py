"""Offline restore checkpoints for the workspace, authority and mock recipient."""
import argparse
from contextlib import closing
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile

from .contracts import SecurityError, canonical_json, fingerprint
from .mock_mail import receipt_database


def _read(database):
    return sqlite3.connect(Path(database).resolve(strict=True).as_uri() + "?mode=ro", uri=True)


def snapshot_checkpoint(database: Path):
    queries = {
        "authority": "SELECT account,paused,connector_enabled FROM authority ORDER BY account",
        "devices": "SELECT account,device,active FROM devices ORDER BY account,device",
        "actions": "SELECT id,account,proposer,reviewer,task_id,task_revision,intent,intent_hash,status,expires_at,"
                   "approval_expires_at,execution_id,submitted_at,receipt FROM approvals ORDER BY sequence",
        "operations": "SELECT account,device,id,fingerprint,result FROM operations ORDER BY account,device,id",
        "events": "SELECT sequence,account,device,kind,action_id,execution_id,at,reason FROM audit ORDER BY sequence",
    }
    try:
        with closing(_read(database)) as db:
            db.execute("BEGIN")
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise sqlite3.DatabaseError
            sections = {name: fingerprint(db.execute(query).fetchall()) for name, query in queries.items()}
            return fingerprint(sections)
    except (OSError, sqlite3.Error, TypeError, ValueError):
        raise SecurityError(409, "无法核对安全账本备份") from None


def verify_snapshot(database: Path, latest_checkpoint: str):
    if (not isinstance(latest_checkpoint, str) or len(latest_checkpoint) != 64
            or not latest_checkpoint.isascii()):
        raise SecurityError(409, "缺少可信的最新授权水位")
    if not hmac.compare_digest(snapshot_checkpoint(database), latest_checkpoint):
        raise SecurityError(409, "备份的授权、撤销或执行记录不是最新状态")
    return True


def verify_candidate_restore(current_workspace: Path, workspace_snapshot: Path,
                             authority_snapshot: Path, latest_checkpoint: str):
    """A restored candidate must pass both existing privacy and new authority gates."""
    from deploy.assistant_migrate import verify_snapshot as verify_workspace

    try:
        fresh_workspace = verify_workspace(current_workspace, workspace_snapshot)
    except (OSError, sqlite3.Error, RuntimeError):
        raise SecurityError(409, "无法核对工作区隐私与提醒水位") from None
    if not fresh_workspace:
        raise SecurityError(409, "工作区备份落后于当前隐私或提醒状态")
    return verify_snapshot(authority_snapshot, latest_checkpoint)


def _workspace(database):
    from deploy.assistant_migrate import workspace_checkpoint

    try:
        return workspace_checkpoint(database)
    except (OSError, sqlite3.Error, TypeError, ValueError, RuntimeError):
        raise SecurityError(409, "无法核对工作区隐私与提醒水位") from None


def _receipts(authority):
    try:
        with closing(_read(receipt_database(authority))) as db:
            db.execute("BEGIN")
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise sqlite3.DatabaseError
            return fingerprint(db.execute("SELECT id,intent_hash,receipt FROM delivered ORDER BY id").fetchall())
    except (OSError, sqlite3.Error, TypeError, ValueError):
        raise SecurityError(409, "无法核对模拟收件箱备份") from None


def write_checkpoint(destination, workspace, authority):
    """Publish a new operator-owned watermark while both writers are stopped."""
    destination = Path(destination)
    if destination.exists():
        raise FileExistsError(destination)
    state = {"version": 1, "workspace": _workspace(workspace),
             "authority": snapshot_checkpoint(authority), "receipts": _receipts(authority)}
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, delete=False) as temporary:
        staged = Path(temporary.name)
        try:
            temporary.write(canonical_json(state) + "\n")
            temporary.flush()
            os.fsync(temporary.fileno())
            temporary.close()
            os.link(staged, destination)
        finally:
            temporary.close()
            staged.unlink()


def _read_document(path):
    with Path(path).open(encoding="utf-8") as handle:
        data = handle.read(8193)
    if len(data) > 8192:
        raise ValueError("恢复清单超出大小限制")
    return json.loads(data)


def _manifest(path):
    try:
        config = _read_document(path)
        workspace = Path(config["workspace_snapshot"])
        state = _read_document(config["trusted_checkpoint"])
        if (not workspace.is_absolute() or not Path(config["trusted_checkpoint"]).is_absolute()
                or set(state) != {"version", "workspace", "authority", "receipts"}
                or type(state["version"]) is not int or state["version"] != 1
                or not all(isinstance(state[name], str) and re.fullmatch(r"[0-9a-f]{64}", state[name])
                           for name in ("workspace", "authority", "receipts"))):
            raise ValueError
    except (OSError, KeyError, TypeError, ValueError):
        raise SecurityError(409, "缺少可信的最新恢复水位") from None
    return workspace, state


def _verify_workspace(workspace, checkpoint):
    if not hmac.compare_digest(_workspace(workspace), checkpoint):
        raise SecurityError(409, "工作区备份落后于当前隐私或提醒状态")


def verify_workspace_manifest(manifest, database):
    workspace, state = _manifest(manifest)
    if workspace.resolve() != Path(database).resolve():
        raise SecurityError(409, "恢复清单与配置的工作区不一致")
    _verify_workspace(workspace, state["workspace"])
    return _binding(workspace, state)


def _binding(workspace, state):
    return fingerprint([str(workspace.resolve()), state])


def verify_manifest(manifest, authority):
    workspace, state = _manifest(manifest)
    _verify_workspace(workspace, state["workspace"])
    verify_snapshot(authority, state["authority"])
    if not hmac.compare_digest(_receipts(authority), state["receipts"]):
        raise SecurityError(409, "模拟收件箱备份不是最新状态")
    return _binding(workspace, state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    capture = actions.add_parser("capture")
    capture.add_argument("--workspace", required=True, type=Path)
    capture.add_argument("--authority", required=True, type=Path)
    capture.add_argument("--output", required=True, type=Path)
    verify = actions.add_parser("verify")
    verify.add_argument("--manifest", required=True, type=Path)
    verify.add_argument("--authority", required=True, type=Path)
    options = parser.parse_args()
    try:
        if options.action == "capture":
            write_checkpoint(options.output, options.workspace, options.authority)
        else:
            verify_manifest(options.manifest, options.authority)
    except (OSError, SecurityError):
        parser.exit(1, "恢复水位操作未通过。请核对当前副本、操作权限及可信水位。\n")
    print("恢复水位操作通过。")


if __name__ == "__main__":
    main()
