"""Offline session retrieval on LongMemEval-style JSON. No generation or data downloads.

This is a retrieval diagnostic, not the benchmark's end-to-end answer score.
The index only sees ordinary roles, dates and content. Gold labels are used after retrieval.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from time import perf_counter

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from assistant import memory  # noqa: E402

ZONE = timezone(timedelta(hours=8))


def rows(path, chunk_size=1 << 20):
    """Iterate a JSON array without materializing the full corpus in memory."""
    if chunk_size < 1:
        raise ValueError("Expected a positive chunk size")
    decoder = json.JSONDecoder()
    with path.open(encoding="utf-8-sig") as stream:
        def nonempty(buffer):
            buffer = buffer.lstrip()
            while not buffer:
                chunk = stream.read(chunk_size)
                if not chunk:
                    break
                buffer = chunk.lstrip()
            return buffer

        data = nonempty("")
        if not data.startswith("["):
            raise ValueError("Expected a JSON array")
        data = data[1:]
        first = True
        while True:
            data = nonempty(data)
            if data.startswith("]"):
                if nonempty(data[1:]):
                    raise ValueError("Trailing data after JSON array")
                return
            if not first:
                if not data.startswith(","):
                    raise ValueError("Invalid separator")
                data = nonempty(data[1:])
            if not data.startswith("{"):
                raise ValueError("Expected a JSON object")
            first = False
            while True:
                try:
                    value, end = decoder.raw_decode(data)
                    break
                except json.JSONDecodeError:
                    chunk = stream.read(chunk_size)
                    if not chunk or len(data) > (16 << 20):
                        raise
                    data = (data + chunk).lstrip()
            yield value
            data = data[end:]


def date(value):
    day, _, clock = value.split()
    return datetime.strptime(day + " " + clock, "%Y/%m/%d %H:%M").replace(tzinfo=ZONE)


def measure(example, model):
    now = date(example["question_date"])
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        memory.initialize(db)
        sessions = example["haystack_sessions"]
        if len(sessions) != len(example["haystack_session_ids"]):
            raise ValueError("Mismatched session IDs")
        eligible = set()
        for i, (turns, day) in enumerate(zip(sessions, example["haystack_dates"], strict=True)):
            at = date(day)
            if at > now:
                continue
            eligible.add(i)
            for j, turn in enumerate(turns):
                memory.ingest(db, "test", str(i), f"{i}/{j}", turn["role"], turn["content"], at.isoformat())
        ranker = None
        try:
            if model is not None:
                from assistant.local_encoder import LocalIndex
                ranker = LocalIndex("test", model)
                while ranker.refresh(db, now.timestamp()):
                    pass
            start = perf_counter()
            args = dict(ranker=ranker) if ranker else {}
            result = memory.recall(db, "test", example["question"], now.isoformat(), **args)
            latency = (perf_counter() - start) * 1000
        finally:
            if ranker:
                ranker.close()
    # IDs may expose the correct answer in some datasets. Keep them out of the ledger.
    ids = example["haystack_session_ids"]
    returned = [int(r["cid"]) for r in result]
    if not set(returned) <= eligible:
        raise AssertionError("Retrieved a session outside the question's time window")
    retrieved = list(dict.fromkeys(ids[i] for i in returned))[:5]
    gold = set(example["answer_session_ids"])
    if example["question_id"].endswith("_abs") or not gold:
        return "insufficient", dict(total=1, empty=int(not retrieved)), latency
    marked = set()
    for row in result:
        i, j = map(int, row["source_id"].split("/"))
        if sessions[i][j].get("has_answer"):
            marked.add(i)
    available = {ids[i] for i in eligible}
    # The most recently *recorded* annotated session is only a retrieval
    # diagnostic. The facts it describes can have earlier effective dates.
    dated = {i: date(example["haystack_dates"][i]) for i in eligible
             if ids[i] in gold and any(turn.get("has_answer") for turn in sessions[i])}
    latest = max(dated.values(), default=None)
    recent = {i for i in dated if dated[i] == latest}
    marked5 = {i for i in marked if ids[i] in retrieved}
    counts = dict(total=1, empty=int(not retrieved), available=int(bool(gold & available)),
                  all_available5=int(len(gold) <= 5 and gold <= available),
                  hit1=int(bool(retrieved and retrieved[0] in gold)),
                  hit5=int(bool(gold.intersection(retrieved))), all5=int(gold.issubset(retrieved)),
                  marked_turn=int(bool(marked)), complete_marked5=int(gold <= {ids[i] for i in marked5}),
                  latest_available=int(bool(recent)), latest_marked5=int(bool(recent & marked5)))
    return example["question_type"], counts, latency


def evaluate(path, encoder=None, partition="all"):
    model = None
    if encoder:
        from assistant.local_encoder import SentenceModel
        model = SentenceModel(encoder.resolve(strict=True))
    totals = defaultdict(Counter)
    times = []
    for example in rows(path):
        split = int(hashlib.sha256(example["question_id"].encode()).hexdigest()[:8], 16) % 5
        if partition != "all" and (partition == "development") != (split == 0):
            continue
        category, counts, latency = measure(example, model)
        totals[category].update(counts)
        if category != "insufficient":
            totals["answerable"].update(counts)
        times.append(latency)
        if len(times) % 25 == 0:
            print("Questions processed", len(times), file=sys.stderr, flush=True)
    if not times:
        raise ValueError("No records in this partition")
    times.sort()
    return {"partition": partition, "examples": len(times), "counts": totals,
            "p95_lookup_ms": round(times[int(len(times)*.95)], 2)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--encoder", type=Path)
    parser.add_argument("--partition", choices=("development", "test", "all"), default="all")
    arguments = parser.parse_args()
    print(json.dumps(evaluate(arguments.dataset, arguments.encoder, arguments.partition), sort_keys=True))
