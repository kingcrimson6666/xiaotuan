"""Read one account's consent-filtered turn context through an authenticated Unix socket."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
from socketserver import BaseRequestHandler
import sqlite3
import time

from .ipc import encode


MAX_REQUEST = 65536
MAX_RESPONSE = 16384
MAX_SESSION = 256
MAX_QUERY = 12000
TURN_BUDGET = .12
SOCKET_BUDGET = .4
CONTEXT_PREFIX = "PA-RECALL-V1 "


def recall_for_turn(database, account, session_id, query, *, now=None, ranker=None):
    from assistant import agenda, items, meetings, memory
    from assistant.context import compose
    from native_sync import bound_conversation

    if not session_id or not isinstance(query, str):
        return ""
    if now is None:
        now = datetime.now(timezone.utc).isoformat()
    deadline = time.monotonic() + TURN_BUDGET
    try:
        uri = Path(database).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=.025)) as db:
            db.row_factory = sqlite3.Row
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 500)
            db.execute("BEGIN")
            bound = bound_conversation(db, account, session_id)
            if not bound or not memory.sanitize(query) or db.execute(
                    "SELECT 1 FROM pa_mem_rules WHERE account=? AND kind='cid' AND key=?",
                    (account, bound)).fetchone():
                return ""
            version = memory.epoch(db, account)
            schedule = agenda.upcoming(db, account, query, now)
            receipts = [] if schedule is not None else items.receipts(db, account, bound, query, now)
            # A previous message can contain times that this very edit supersedes.
            ledger_only = schedule is not None or meetings.is_named_edit(query)
            facts = [] if ledger_only else memory.recall(
                db, account, query, now, ranker=ranker, exclude_cid=bound)
            context = compose(facts, items.constraints(db, account, now, query), receipts, schedule)
            db.rollback()
            if memory.epoch(db, account) != version:
                return ""
            return context if time.monotonic() <= deadline else ""
    except (sqlite3.Error, ValueError, OSError):
        return ""


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError()
    return remaining


def _read_message(connection, limit, deadline):
    payload = bytearray()
    while len(payload) < limit:
        connection.settimeout(_remaining(deadline))
        chunk = connection.recv(min(4096, limit - len(payload)))
        if not chunk:
            break
        payload.extend(chunk)
        if b"\n" in chunk:
            if not payload.endswith(b"\n") or payload.count(b"\n") != 1:
                break
            return json.loads(payload)
    raise ValueError("Invalid memory relay frame")


def _valid_request(value):
    return (isinstance(value, dict) and set(value) == {"session_id", "query"}
            and isinstance(value["session_id"], str) and 0 < len(value["session_id"]) <= MAX_SESSION
            and isinstance(value["query"], str) and 0 < len(value["query"]) <= MAX_QUERY)


def request_recall(socket_path, session_id, query):
    """Return ephemeral context or an empty string if this route is unavailable."""
    request = {"session_id": session_id, "query": query}
    if not _valid_request(request) or not isinstance(socket_path, str) or not Path(socket_path).is_absolute():
        return ""
    deadline = time.monotonic() + SOCKET_BUDGET
    try:
        payload = encode(request)
        if len(payload) > MAX_REQUEST:
            return ""
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(_remaining(deadline))
            connection.connect(socket_path)
            connection.settimeout(_remaining(deadline))
            connection.sendall(payload)
            response = _read_message(connection, MAX_RESPONSE, deadline)
        if isinstance(response, dict) and set(response) == {"context"}:
            context = response["context"]
            if isinstance(context, str) and context.startswith(CONTEXT_PREFIX):
                return context
    except (AttributeError, OSError, ValueError, RecursionError):
        pass
    return ""


def handle_connection(connection, database, account, *, peer_allowed, ranker=None):
    deadline = time.monotonic() + SOCKET_BUDGET
    try:
        if not peer_allowed(connection):
            return
        request = _read_message(connection, MAX_REQUEST, deadline)
        if not _valid_request(request):
            return
        context = recall_for_turn(database, account, request["session_id"], request["query"], ranker=ranker)
        response = encode({"context": context})
        connection.settimeout(_remaining(deadline))
        connection.sendall(response if len(response) <= MAX_RESPONSE else b'{"context":""}\n')
    except Exception:
        # Keep request text and recall payload out of server diagnostics.
        return


def prepare_recall(database, account):
    """Keep module imports and vocabulary verification outside the first client deadline."""
    from assistant import items, word_vectors  # noqa: F401
    from assistant.context import compose  # noqa: F401
    from assistant.local_encoder import BackgroundIndex
    from native_sync import bound_conversation  # noqa: F401

    word_vectors.model()
    if os.environ.get("PA_SENTENCE_MODEL"):
        return BackgroundIndex(database, account)
    return None


def main():
    import logging
    from .model_proxy import LimitedHTTPServer, _peer_check

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--account", required=True)
    parser.add_argument("--runtime-uid", required=True, type=int)
    parser.add_argument("--socket-path", required=True)
    options = parser.parse_args()
    if (not hasattr(socket, "SO_PEERCRED") or os.environ.get("LISTEN_PID") != str(os.getpid())
            or os.environ.get("LISTEN_FDS") != "1" or not options.database.is_absolute()
            or not Path(options.socket_path).is_absolute() or not options.account.strip()
            or min(options.runtime_uid, os.getuid()) <= 0 or options.runtime_uid == os.getuid()):
        parser.error("Memory relay requires an activated Unix socket and separate non-root identities")

    allowed = _peer_check(options.runtime_uid)

    class Handler(BaseRequestHandler):
        def handle(self):
            handle_connection(self.request, options.database, options.account, peer_allowed=allowed, ranker=ranker)

    listener = socket.socket(fileno=3)
    if (listener.family != socket.AF_UNIX or listener.type != socket.SOCK_STREAM
            or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
            or listener.getsockname() != options.socket_path):
        listener.close()
        parser.error("Unexpected activated listener")
    with LimitedHTTPServer(listener, Handler) as server:
        # Fixed lifecycle events only. Neither the query nor exception contents are logged.
        lifecycle = logging.getLogger("assistant.local_encoder")
        lifecycle.setLevel(logging.INFO)
        lifecycle.addHandler(logging.StreamHandler())
        lifecycle.propagate = False
        ranker = prepare_recall(options.database, options.account)
        try:
            server.serve_forever()
        finally:
            if ranker:
                ranker.close()


if __name__ == "__main__":
    main()
