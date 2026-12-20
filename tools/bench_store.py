"""Bounded, local SQLite measurement. Never opens an existing workspace."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from engine import Engine
from store import Store


def seed(store):
    main = store.open("demo")["main_id"]
    engine = Engine(store, object(), inline_routing=True,
                    router=lambda text, items: [{"action": "new", "title": text, "text": text}])
    try:
        for n in range(50):
            engine.submit("demo", f"req-{n}", main, f"Task {n}")
            row = engine.claim()
            if not row:
                raise RuntimeError("Failed to prepare sample")
            engine.finish(row, "completed", answer="answer " + str(n) + " details" * 32)
    finally:
        engine.stop()
    with store.tx(True) as db:
        at = "2025-01-02T00:00:00+00:00"
        db.executemany("""INSERT INTO conversations(account,id,kind,main_id,title,updated_at,created_at)
            VALUES('demo',?,'child',?,?,?,?)""",
            ((f"c-{n}", main, f"history {n}", at, at) for n in range(800)))
        db.executemany("""INSERT INTO records(account,id,conversation_id,request_id,role,text,created_at)
            VALUES('demo',?,?,'req-0','assistant',?,?)""",
            ((f"r-{n}", f"c-{n//15}", "note " * 64 + ("target" if n % 60 == 59 else ""), at)
             for n in range(12000)))
    return main


def measure(store, operation):
    sample = operation()
    fingerprint = hashlib.sha256(json.dumps(sample, sort_keys=True).encode()).hexdigest()
    statements = []
    tx = store.tx

    @contextmanager
    def traced():
        with tx() as db:
            db.set_trace_callback(statements.append)
            yield db

    with patch.object(store, "tx", traced):
        if sample != operation():
            raise RuntimeError("Unstable result")
    durations = []
    for _ in range(11):
        start = time.perf_counter_ns()
        result = operation()
        durations.append((time.perf_counter_ns() - start) / 1e6)
        if result != sample:
            raise RuntimeError("Result changed during timing")
    return {"rows": len(sample["items"] if "items" in sample else sample["conversations"]),
            "reads": sum(q.lstrip().upper().startswith(("SELECT", "WITH")) for q in statements),
            "median_ms": round(statistics.median(durations), 3), "sha256": fingerprint}


def report(store, main):
    return {"main": measure(store, lambda: store.timeline("demo", main, limit=100)),
            "search": measure(store, lambda: store.search_conversations("demo", "target", 0, 50)),
            "recent": measure(store, lambda: store.search_conversations("demo", "", 0, 50))}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="xt-query-") as home:
        demo = Store(Path(home) / "work.db")
        print(json.dumps(report(demo, seed(demo)), indent=2))
