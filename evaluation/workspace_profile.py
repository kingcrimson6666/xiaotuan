"""Small, deterministic fixtures for local read-path checks. No real account or model."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from assistant import memory
from assistant.service import Assistant
from engine import Engine
from store import Store


def directory_reads():
    with TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "workspace.sqlite")
        Assistant(store, ("fixture",))
        engine = Engine(store, object())
        store.open("fixture")
        for i in range(36):
            store.create("fixture", f"讨论 {i}")
        with store.tx() as db:
            queries = []
            db.set_trace_callback(queries.append)
            rows = engine.candidates(db, "fixture")
            db.set_trace_callback(None)
        assert len(rows) == 36
        return {"conversations": len(rows), "sql_statements": len(queries)}


def memory_window():
    size, limit, rounds = 10_000, 500, 7
    now = datetime(2026, 12, 12, tzinfo=timezone.utc)
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        memory.initialize(db)
        db.executemany("""INSERT INTO pa_mem_sources(account,source_id,cid,role,at)
            VALUES ('fixture',?,'demo','user',?)""",
            ((str(i),(now-timedelta(seconds=i)).isoformat()) for i in range(size)))
        db.executemany("""INSERT INTO pa_mem_facts
            (account,id,source_id,text,kind,scope,slot,valid_from,verified_at)
            VALUES ('fixture',?,?,?,'fact','','',?,?)""",
            ((str(i),str(i),f"一条合成记录 {i}",now.timestamp()-i,now.isoformat()) for i in range(size)))
        db.commit()

        def read(mode):
            if mode == "materialize_then_slice":
                return memory.listing(db, "fixture", now)[:limit]
            return memory.listing(db, "fixture", now, limit=limit)

        times = {"materialize_then_slice": [], "sql_limit": []}
        reference = read("materialize_then_slice")
        assert len(reference) == limit and read("sql_limit") == reference
        for i in range(rounds):
            for mode in (times if i % 2 == 0 else reversed(times)):
                start = perf_counter()
                rows = read(mode)
                times[mode].append((perf_counter()-start)*1000)
                assert rows == reference
        return {"rows": size, "limit": limit, "runs": rounds, "same_result": True,
                "median_ms": {k: round(median(v), 3) for k,v in times.items()}}


if __name__ == "__main__":
    print(json.dumps({"directory": directory_reads(), "memory": memory_window()}, indent=2))
