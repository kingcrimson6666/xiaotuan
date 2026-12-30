"""Opt-in Linux check for the local ONNX relay. No external network or production files."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
from socketserver import BaseRequestHandler
import sqlite3
import sys
import tempfile
import threading
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from assistant import items, memory  # noqa: E402
from evaluation.transfer_memory import CASES  # noqa: E402
from security import memory_relay  # noqa: E402
from security.model_proxy import LimitedHTTPServer, _peer_check  # noqa: E402


def require(ok, description):
    if not ok:
        raise RuntimeError(description)


def seed(db):
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    memory.initialize(db)
    items.initialize(db)
    db.execute("CREATE TABLE hermes_bindings(account,conversation_id,logical_id)")
    db.executemany("INSERT INTO hermes_bindings VALUES (?,?,?)",
                   [("a", "turn", "bound"), ("b", "other", "unrelated")])
    then = (datetime.now(timezone.utc) - timedelta(days=120)).isoformat()
    for idx, (fact, _) in enumerate(CASES):
        memory.ingest(db, "a", "source", str(idx), "user", fact, then)
    home = memory.ingest(db, "a", "address", "home", "user", "我住在苏州", then)
    memory.ingest(db, "b", "other", "other", "user", "我住在宁波", then)
    db.commit()
    return home


def timed_probe(index, db, path, home):
    sock = str(path.with_suffix(".sock"))
    allowed = _peer_check(os.getuid())

    class Handler(BaseRequestHandler):
        def handle(self):
            memory_relay.handle_connection(self.request, path, "a", peer_allowed=allowed, ranker=index)

    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(sock)
    listener.listen(8)
    times = []

    def ask(q, session="bound"):
        start = time.perf_counter()
        answer = memory_relay.request_recall(sock, session, q)
        times.append((time.perf_counter() - start) * 1000)
        return answer

    with LimitedHTTPServer(listener, Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
        thread.start()
        try:
            require("苏州" in ask("我住在哪儿？"), "initial lookup unavailable")
            require(not ask("我住在哪儿？", "unrelated"), "unexpected cross-account reply")
            require(index._loaded.wait(15) and index.index is not None, "optional model unavailable")
            model = index.index
            timeout = time.monotonic() + 15
            while len(model._rows) < len(CASES) + 1 and time.monotonic() < timeout and not model._closing.wait(.05):
                pass
            require(len(model._rows) == len(CASES) + 1, "sentence index unavailable")
            hit, wrong = 0, 0
            for fact, q in CASES:
                response = ask(q)
                if response:
                    rows = json.loads(response[response.index("{"):])["证据"]
                    if rows and rows[0]["内容"] == fact:
                        hit += 1
                    else:
                        wrong += 1
            require(not wrong and hit >= 17, "insufficient evidence quality")
            with ThreadPoolExecutor(max_workers=3) as clients:
                answers = list(clients.map(ask, ["我住在哪儿？"] * 30))
            require(all("苏州" in answer and "宁波" not in answer for answer in answers), "lost or misrouted reply")
            for step in ("correct", "forget"):
                memory.command(db, "a", step, home, {"text": "我住在青岛"}, datetime.now(timezone.utc).isoformat())
                db.commit()
                answer = ask("我住在哪儿？")
                require("苏州" not in answer, "stale evidence")
                require("青岛" in answer if step == "correct" else not answer, "incorrect revocation")
            memory.command(db, "a", "disable_source", "turn", {}, datetime.now(timezone.utc).isoformat())
            db.commit()
            require(not any(ask(q) for _, q in CASES[:3]), "disabled thread received context")
            require(not model._closing.is_set(), "sentence index unloaded")
            return dict(semantic_hit=hit, semantic_total=len(CASES), wrong=wrong, concurrent=len(answers),
                        corrected=True, erased=True, disabled=True, queries=len(times), first_ms=round(times[0], 2),
                        p95_ms=round(sorted(times)[int(.95 * len(times))], 2), max_ms=round(max(times), 2))
        finally:
            server.shutdown()
            thread.join(2)


def run(folder):
    require(sys.platform.startswith("linux"), "This check requires Linux peer credentials")
    os.environ["PA_SENTENCE_MODEL"] = str(Path(folder).resolve(strict=True))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "fixture.db"
        with closing(sqlite3.connect(path)) as db:
            home = seed(db)
            index = memory_relay.prepare_recall(path, "a")
            require(index is not None, "optional model unavailable or insufficient memory")
            try:
                return timed_probe(index, db, path, home)
            finally:
                index.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--encoder", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().encoder)))
