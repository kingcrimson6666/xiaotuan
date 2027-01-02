"""Read-only checks for a private systemd snapshot and a separately pinned start plan.

No service is started, enabled or reloaded. The plan, snapshot and credentials stay
on the deployment host. Never execute commands found in a unit or print its values.
"""
import argparse
from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import stat
import sys


_UNIT = re.compile(r"[a-zA-Z0-9][\w.-]*@?\.(?:socket|service)", re.ASCII)
_DROP = re.compile(r"[\w.-]+[.]conf", re.ASCII)


class CheckFailed(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise CheckFailed(reason)


def _regular(path):
    require(path.is_file() and path.absolute() == path.resolve(strict=True), "missing or linked file")
    return path


def _json(path):
    def unique(rows):
        result = dict(rows)
        require(len(rows) == len(result), "repeated JSON key")
        return result

    return json.loads(_regular(path).read_text(encoding="utf-8"), object_pairs_hook=unique)


def check_units(folder, manifest, names):
    """Verify the exact set, including drop-ins. Never dereference symlinks."""
    require(folder.is_dir() and folder.resolve() == folder.absolute(), "invalid unit directory")
    require(isinstance(manifest, dict) and manifest, "empty manifest")
    bases = {name for name in manifest if _UNIT.fullmatch(name)}
    require(bases == names, "unexpected or missing unit")
    expected = set(manifest)
    actual = set()
    for entry in folder.rglob("*"):
        mode = entry.lstat().st_mode
        if stat.S_ISDIR(mode):
            require(entry.parent == folder and entry.name.endswith(".d")
                    and entry.name[:-2] in bases, "unexpected unit directory")
            continue
        require(stat.S_ISREG(mode) and entry.stat().st_nlink == 1, "linked or special file")
        require(not mode & 0o022, "writable unit")
        actual.add(entry.relative_to(folder).as_posix())
    require(actual == expected, "unexpected or missing file")
    for name in sorted(expected):
        if name not in bases:
            parent, _, leaf = name.partition("/")
            require(parent.endswith(".d") and parent[:-2] in bases and _DROP.fullmatch(leaf),
                    "invalid drop-in")
        meta = manifest[name]
        require(isinstance(meta, dict) and re.fullmatch(r"[0-9a-f]{64}", meta.get("sha256", "")),
                "invalid file digest")
        raw = _regular(folder / name).read_bytes()
        require(hashlib.sha256(raw).hexdigest() == meta["sha256"], "changed unit")
    return len(actual)


def _list(values):
    require(isinstance(values, list) and all(isinstance(n, str) and _UNIT.fullmatch(n) for n in values),
            "invalid unit list")
    require(len(values) == len(set(values)), "repeated unit")
    return set(values)


def start_order(plan):
    """Independent ordering constraints add readiness gates to native unit dependencies."""
    require(isinstance(plan, dict) and set(plan) == {"active", "on_demand", "providers", "after"},
            "invalid plan")
    active = _list(plan["active"])
    dormant = _list(plan["on_demand"])
    require(active and active.isdisjoint(dormant), "bad startup classes")
    require(not any("@." in u for u in active), "template is not a boot target")
    sockets = {n for n in active if n.endswith(".socket")}
    providers = plan["providers"]
    require(isinstance(providers, dict) and set(providers) == sockets, "unbound socket")
    require(all(isinstance(n, str) and n.endswith(".service") and n in active | dormant
                for n in providers.values()), "invalid socket provider")
    require(dormant <= set(providers.values()), "unreachable service")
    edges = plan["after"]
    require(isinstance(edges, dict) and set(edges) == active, "missing start decision")
    waiting = {key: _list(values) for key, values in edges.items()}
    for u, blockers in waiting.items():
        require(blockers <= active and u not in blockers, "invalid ordering edge")
    for socket, provider in providers.items():
        if provider in active:
            require(socket in waiting[provider], "socket not ready before service")
    levels = []
    while waiting:
        ready = {u for u in waiting if not waiting[u]}
        require(ready, "dependency cycle")
        levels.append(sorted(ready))
        waiting = {u: remaining - ready for u, remaining in waiting.items() if u not in ready}
    return levels


def check_snapshot(root):
    plan = _json(root / "plan.json")
    levels = start_order(plan)
    names = set(plan["active"]) | set(plan["on_demand"])
    files = check_units(root / "units", _json(root / "manifest.json"), names)
    return {"files": files, "units": len(names), "active": len(plan["active"]),
            "on_demand": len(plan["on_demand"]), "levels": list(map(len, levels))}


def readiness(plan, statuses):
    """Evaluate sampled state, not permanence or the readiness of the application protocol."""
    start_order(plan)
    issues = Counter()
    for name in plan["active"]:
        status = statuses.get(name, {})
        if status.get("ActiveState") != "active" or status.get("NeedDaemonReload") != "no":
            issues["not_active_or_stale"] += 1
        elif name.endswith(".socket") and status.get("SubState") not in ("listening", "running"):
            issues["not_listening"] += 1
        elif name.endswith(".service"):
            if status.get("Type") == "oneshot":
                if status.get("SubState") != "exited" or status.get("Result") != "success":
                    issues["bad_oneshot"] += 1
            elif status.get("SubState") != "running" or int(status.get("MainPID", 0)) < 2:
                issues["missing_process"] += 1
    return dict(issues)


def check_backup(path, required=()):
    """Inspect a *finished* SQLite backup. Never point this at the live database."""
    backup = _regular(path)
    require(backup.stat().st_size > 0, "empty database")
    require(all(not Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")),
            "backup still in use")
    with closing(sqlite3.connect(backup.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        present = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        require(present and set(required) <= present, "missing tables")
        require(db.execute("PRAGMA quick_check").fetchall() == [("ok",)], "invalid backup")
        require(db.execute("PRAGMA foreign_key_check").fetchone() is None, "broken references")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--backup", type=Path)
    parser.add_argument("--require-table", action="append", default=[])
    args = parser.parse_args()
    try:
        report = check_snapshot(args.snapshot)
        if args.backup:
            report["backup_verified"] = check_backup(args.backup, args.require_table)
        elif args.require_table:
            raise CheckFailed("no backup specified")
    except (ValueError, KeyError, TypeError, sqlite3.Error, OSError, RuntimeError) as error:
        print(json.dumps({"ok": False, "reason": str(error) if isinstance(error, CheckFailed)
                          else type(error).__name__}), file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, **report, "scope": "offline"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
