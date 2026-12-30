"""Exercise index turnover on disk and inject a pressure signal into the test index only."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from assistant import memory  # noqa: E402
from assistant.local_encoder import _LIMIT  # noqa: E402
from evaluation.verify_local_encoder import require, seed  # noqa: E402
from security import memory_relay  # noqa: E402


def stamp(ago=0):
    return (datetime.now(timezone.utc) - timedelta(days=ago)).isoformat()


def until(condition, timeout, label):
    start = time.monotonic()
    while not condition():
        if time.monotonic() - start >= timeout:
            raise RuntimeError(label)
        time.sleep(.1)
    return round(time.monotonic() - start, 2)


def exercise(db, path, index, old, home):
    def ask(q, session="bound"):
        return memory_relay.recall_for_turn(path, "a", session, q, ranker=index)

    require(index is not None and index._loaded.wait(20) and index.index is not None, "Encoder unavailable")
    live = index.index
    warm = until(lambda: len(live._rows) == _LIMIT, 120, "Index never reached its bound")
    old_query = "夏槐项目的负责人是谁？"
    recent_query = "今秋项目的负责人是谁？"
    with live._guard:
        require(all(key[0] not in (old, home) for key in live._rows), "Old examples still in sentence index")
    require("方映宁" in ask(old_query) and "苏州" in ask("我住在哪儿？"), "Older history lost")
    require(not ask(old_query, "unrelated"), "Foreign conversation received context")

    new = memory.ingest(db, "a", "recent", "fresh", "user", "今秋项目负责人是许云群。", stamp())
    db.commit()
    changed = until(lambda: (new, 1) in live._rows, 15, "No refresh after commit")
    require(len(live._rows) == _LIMIT and "许云群" in ask(recent_query), "New record not visible at capacity")

    memory.command(db, "a", "correct", new, {"text": "今秋项目负责人是叶青枫。"}, stamp())
    db.commit()
    answer = ask(recent_query)
    require("叶青枫" in answer and "许云群" not in answer, "Old revision survived correction")

    # No change to system limits or available memory. Only this worker sees the injected signal.
    with patch.object(live, "_pressure", return_value=True) as signal:
        until(lambda: live.model is None, 8, "Optional encoder stayed resident")
        require(signal.called and live._matrix is None and not live._rows, "Index was not released")
    require("叶青枫" in ask(recent_query), "Corrected fact lost during fallback")
    memory.command(db, "a", "forget", new, {}, stamp())
    db.commit()
    answer = ask(recent_query)
    require("叶青枫" not in answer and "许云群" not in answer, "Forgotten record returned")
    require("方映宁" in ask(old_query) and not ask(old_query, "unrelated"), "History or isolation lost")
    return dict(capacity=_LIMIT, fill_seconds=warm, refresh_seconds=changed,
                old_recalled=True, pressure_simulated=True, released=True, revocation_checked=True)


def run(encoder):
    folder = str(encoder.resolve(strict=True))
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, PA_SENTENCE_MODEL=folder):
        path = Path(tmp) / "capacity.db"
        with closing(sqlite3.connect(path)) as db:
            home = seed(db)
            old = memory.ingest(db, "a", "early", "old", "user", "夏槐项目负责人是方映宁。", stamp(190))
            for i in range(1700):
                text = f"我上周在馆里帮忙整理了借阅记录第{i}册，然后和同事讨论了馆藏的分类。"
                memory.ingest(db, "a", f"visit{i % 85}", f"f{i}", "user", text, stamp(20 + i % 18))
            db.commit()
            count = db.execute(
                "SELECT count(*) FROM pa_mem_facts WHERE account='a' AND expires IS NULL").fetchone()[0]
            require(count > _LIMIT and old and home, "Expected a ledger larger than the index")
            index = memory_relay.prepare_recall(path, "a")
            require(index is not None, "Local sentence model required")
            with closing(index):
                return dict(durable_at_start=count, **exercise(db, path, index, old, home))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--encoder", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().encoder)))
