"""Fence workspace mutations while the approval authority commits a linked action."""
import argparse
import hmac
import json
import os
import re
import signal
import socket
import socketserver
import sqlite3
import stat
import struct
import time
from contextlib import closing, contextmanager
from pathlib import Path

from assistant import memory
from assistant.items import LIVE, source_unavailable
from assistant.scheduling import instant
from .contracts import DIGEST, SecurityError, fingerprint, identifier


FENCE_OWNER_UID = 0
MAX_FRAME = 4096
FENCE_TIMEOUT = 0.1
LOOKUP_TIMEOUT = 0.35
FENCE_ID = re.compile(r"[0-9a-f]{1,16}:[0-9a-f]{1,16}\Z")


def _unavailable():
    return SecurityError(503, "事项来源暂不可核对")


def _stale():
    return SecurityError(409, "事项已变更、暂停或关联资料不可用")


@contextmanager
def workspace_fence(path, *, exclusive):
    """Lock a provisioned local file, using a bounded shared wait for approvals."""
    try:
        import fcntl

        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            file = os.fstat(fd)
            if (not stat.S_ISREG(file.st_mode) or file.st_uid != FENCE_OWNER_UID
                    or file.st_mode & 0o222 or file.st_nlink != 1):
                raise _unavailable()
            if exclusive:
                fcntl.flock(fd, fcntl.LOCK_EX)
            else:
                deadline = time.monotonic() + FENCE_TIMEOUT
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise _unavailable() from None
                        time.sleep(0.005)
                    else:
                        break
            identity = f"{file.st_dev:x}:{file.st_ino:x}"
        except BaseException:
            os.close(fd)
            raise
    except (ImportError, OSError, AttributeError) as exc:
        raise _unavailable() from exc
    try:
        yield identity
    finally:
        os.close(fd)


def check_workspace_fence(db, lock_identity, *, allow_unbound=False):
    present = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_fence_binding'").fetchone()
    if present:
        existing = db.execute("SELECT identity FROM source_fence_binding WHERE singleton=1").fetchone()
        if lock_identity is None or existing is None or existing[0] != lock_identity:
            raise _unavailable()
    elif lock_identity is not None and not allow_unbound:
        raise _unavailable()
    return present is not None


def bind_workspace_fence(db, lock_identity):
    present = check_workspace_fence(db, lock_identity, allow_unbound=True)
    if not present and lock_identity is not None:
        db.execute("CREATE TABLE source_fence_binding (singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
                   "identity TEXT NOT NULL)")
        db.execute("INSERT INTO source_fence_binding VALUES(1,?)", (lock_identity,))


def _available_record(db, account, source):
    canonical = memory._canonical(db, account, source)
    if canonical != memory._canonical(db, account, canonical):
        raise _stale()
    rows = db.execute("""SELECT id, conversation_id, text, role, kind, created_at,
          evidence OR (kind='native_receipt' AND EXISTS (SELECT 1 FROM pa_native n
              WHERE n.account=r.account AND n.cid=r.conversation_id AND n.sid=r.id)) AS available,
          EXISTS (SELECT 1 FROM inbox_native_unavailable u WHERE u.account=r.account
              AND u.conversation_id=r.conversation_id) AS offline,
          EXISTS (SELECT 1 FROM pa_mem_sources m WHERE m.account=r.account
              AND m.source_id=r.id AND m.blocked=1) AS blocked
        FROM records r WHERE account=? AND id IN (?,?) ORDER BY id""", (account, source, canonical)).fetchall()
    if not any(row[0] == canonical for row in rows):
        raise _stale()
    for sid, cid, text, role, _kind, _created_at, available, offline, blocked in rows:
        if not available or offline or blocked or role != "user" or memory.forbidden(db, account, cid, sid, text):
            raise _stale()
    return [source, canonical, fingerprint([list(row) for row in rows])]


def _valid_title(value):
    return (isinstance(value, str) and len(value) <= 300 and bool(value.strip())
            and all(ord(char) >= 32 and ord(char) != 127 and not 0xD800 <= ord(char) <= 0xDFFF
                    for char in value))


def read_task_snapshot(db, account, task_id):
    """Read a descriptor within a workspace snapshot. Return no raw evidence."""
    identifier(account, "账号编号")
    identifier(task_id, "事项编号")
    row = db.execute("SELECT body,revision FROM pa_items WHERE account=? AND id=?", (account, task_id)).fetchone()
    if row is None:
        raise _stale()
    body, revision = row
    try:
        item = json.loads(body)
        title = item["title"]
        cid = item["cid"]
        if (item["id"] != task_id or item["status"] not in LIVE or type(revision) is not int
                or type(item["revision"]) is not int or item["revision"] != revision
                or not 1 <= revision <= 2**31 - 1 or not _valid_title(title)
                or source_unavailable(item)
                or not isinstance(cid, str) or not cid):
            raise _stale()
        raw_expiry = item["expires_at"]
        expires_at = instant(raw_expiry).timestamp() if raw_expiry is not None else None
        if expires_at is not None and not 0 < expires_at < 2**40:
            raise _stale()
        declared_sources = item.get("sources", [])
        if not isinstance(declared_sources, list):
            raise _stale()
        sources = [item["source_id"], *declared_sources]
        sources.extend(source[0] for source in db.execute(
            "SELECT source FROM pa_item_edges WHERE account=? AND id=?", (account, task_id)))
        if not all(isinstance(source, str) and source for source in sources):
            raise _stale()
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise _stale() from exc

    if db.execute("""SELECT 1 FROM pa_hold WHERE account=? AND cid=?
          UNION ALL SELECT 1 FROM inbox_native_unavailable WHERE account=? AND conversation_id=?
          UNION ALL SELECT 1 FROM pa_mem_rules WHERE account=? AND kind='cid' AND key=?""",
                  (account, cid, account, cid, account, cid)).fetchone():
        raise _stale()
    if not db.execute("SELECT 1 FROM conversations WHERE account=? AND id=?", (account, cid)).fetchone():
        raise _stale()
    refs = [_available_record(db, account, source) for source in sorted(set(sources))]
    return {"revision": revision, "title": title, "expires_at": expires_at,
            "fingerprint": fingerprint([account, task_id, body, refs])}


def _peer_uid(connection):
    credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", credentials)[1]


def _send(connection, payload):
    packet = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode() + b"\n"
    if len(packet) > MAX_FRAME:
        raise _unavailable()
    connection.sendall(packet)


def _receive(connection):
    with connection.makefile("rb") as stream:
        packet = stream.readline(MAX_FRAME + 1)
    if len(packet) > MAX_FRAME or not packet.endswith(b"\n"):
        raise _unavailable()
    result = json.loads(packet)
    if not isinstance(result, dict):
        raise _unavailable()
    return result


def create_server(path, authority_uid, database):
    if not hasattr(socket, "SO_PEERCRED"):
        raise RuntimeError("事项来源代理需要 Linux 对端身份校验")
    uri = Path(database).resolve(strict=True).as_uri() + "?mode=ro"

    class Broker(socketserver.UnixStreamServer):
        request_queue_size = 20

        def verify_request(self, connection, _):
            try:
                return _peer_uid(connection) == authority_uid
            except OSError:
                return False

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            connection = self.request
            connection.settimeout(LOOKUP_TIMEOUT)
            try:
                request = _receive(connection)
                lock_id = request.get("fence")
                if (set(request) != {"account", "task_id", "fence"} or not isinstance(lock_id, str)
                        or not FENCE_ID.fullmatch(lock_id)):
                    raise _unavailable()
                with closing(sqlite3.connect(uri, uri=True, timeout=0.1, isolation_level=None)) as db:
                    db.execute("BEGIN")
                    binding = db.execute("SELECT identity FROM source_fence_binding WHERE singleton=1").fetchone()
                    if binding is None or not hmac.compare_digest(binding[0], lock_id):
                        raise _unavailable()
                    descriptor = read_task_snapshot(db, request["account"], request["task_id"])
                _send(connection, {"descriptor": descriptor})
            except (SecurityError, OSError, sqlite3.Error, ValueError, TypeError, RecursionError) as exc:
                try:
                    _send(connection, {"status": 409 if getattr(exc, "status", None) == 409 else 503})
                except OSError:
                    pass

    return Broker(str(path), Handler)


class SourceGuard:
    """The authority holds this context until its own ledger transaction commits."""

    def __init__(self, socket_path, fence_path, product_uid):
        self.socket_path = str(socket_path)
        self.fence_path = fence_path
        self.product_uid = product_uid

    @contextmanager
    def acquire(self):
        with workspace_fence(self.fence_path, exclusive=False) as lock_identity:
            active = True
            deadline = time.monotonic() + LOOKUP_TIMEOUT

            def lookup(account, task_id):
                if not active:
                    raise _unavailable()
                return self._lookup(account, task_id, lock_identity, deadline)

            try:
                yield lookup
            finally:
                active = False

    def _lookup(self, account, task_id, lock_identity, deadline):
        def remaining():
            budget = deadline - time.monotonic()
            if budget <= 0:
                raise _unavailable()
            return budget

        try:
            with socket.socket(socket.AF_UNIX) as connection:
                connection.settimeout(remaining())
                connection.connect(self.socket_path)
                if _peer_uid(connection) != self.product_uid:
                    raise _unavailable()
                connection.settimeout(remaining())
                _send(connection, {"account": account, "task_id": task_id, "fence": lock_identity})
                connection.settimeout(remaining())
                result = _receive(connection)
        except (AttributeError, OSError, ValueError, RecursionError) as exc:
            raise _unavailable() from exc
        if result == {"status": 409}:
            raise _stale()
        descriptor = result.get("descriptor")
        if (set(result) != {"descriptor"} or not isinstance(descriptor, dict)
                or set(descriptor) != {"revision", "title", "expires_at", "fingerprint"}):
            raise _unavailable()
        revision, title, expires, digest = (descriptor[key] for key in ("revision", "title", "expires_at", "fingerprint"))
        if (type(revision) is not int or not 1 <= revision <= 2**31 - 1 or not _valid_title(title)
                or expires is not None and (type(expires) not in (float, int) or not 0 < expires < 2**40)
                or not isinstance(digest, str) or not DIGEST.fullmatch(digest)):
            raise _unavailable()
        return descriptor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--socket", required=True, type=Path)
    parser.add_argument("--authority-uid", required=True, type=int)
    parser.add_argument("--socket-gid", required=True, type=int)
    options = parser.parse_args()
    if (not hasattr(socket, "SO_PEERCRED") or os.geteuid() in (0, options.authority_uid)
            or options.authority_uid <= 0 or options.socket_gid <= 0):
        parser.error("来源代理和权限服务必须使用不同的非 root 身份")

    def terminate(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, terminate)
    os.umask(0o077)
    with create_server(options.socket, options.authority_uid, options.database) as server:
        try:
            os.chown(options.socket, -1, options.socket_gid)
            os.chmod(options.socket, 0o660)
            server.serve_forever()
        finally:
            options.socket.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
