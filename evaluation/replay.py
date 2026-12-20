"""Replay component probes locally or collect independent runs from a JSON adapter.

The adapter receives one UTF-8 JSON request on stdin per fresh variant/run and
returns one object with rows, environment and evidence on stdout. No answer
keys are sent to the adapter. A missing adapter cannot become a baseline.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import sqlite3
import subprocess
from tempfile import NamedTemporaryFile
import time
from datetime import datetime, timedelta
from pathlib import Path

from assistant import items, memory
from .build_cases import encode, load


def insert(db, ev, handler):
    handler(db, *(ev[k] for k in ("account", "cid", "source_id", "role", "text", "at")))


def local_case(db, probe):
    account, now = probe["account"], probe["now"]
    events = sorted(probe["events"], key=lambda e: e["received_at"])
    result = dict(id=probe["id"], notifications=[], items=[], citations=[])
    if probe["query"]:
        for ev in events:
            if ev["received_at"] <= now:
                insert(db, ev, memory.ingest)
        hits = memory.recall(db, account, probe["query"], now)
        result.update(citations=[h["source_id"] for h in hits], context=[h["text"] for h in hits],
                      insufficient=not hits or any(h["ambiguous"] for h in hits))
    else:
        for ev in events:
            insert(db, ev, items.ingest)
        rows = items.listing(db, account, events[-1]["received_at"])
        result["items"] = rows
        moments = {probe["observe_until"]}
        for row in rows:
            if row["remind_at"]:
                moments.add(row["remind_at"])
        if probe["kind"] == "reminder":
            # Exercise both old and new times, including the second scheduler poll.
            scheduled = datetime.fromisoformat(probe["expected"]["start"])
            for delta in (-86400, -1, 0, 1, 60, 86400):
                moments.add((scheduled + timedelta(seconds=delta)).isoformat())
        for moment in sorted(moments):
            if moment < events[-1]["received_at"]:
                continue
            for message in items.tick(db, account, moment):
                result["notifications"].append({**message, "at": moment})
    return result


def component(data):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    try:
        memory.initialize(db)
        items.initialize(db)
        for ev in data["history"]:
            insert(db, ev, memory.ingest)
            if ev.get("tag") == "receipt":
                insert(db, ev, memory.ingest)
        db.commit()
        rows = []
        for case in data["cases"]:
            db.execute("BEGIN")
            start = time.perf_counter()
            try:
                row = local_case(db, case)
            except Exception as exc:
                row = dict(id=case["id"], error=type(exc).__name__)
            finally:
                db.rollback()
            row["elapsed_ms"] = round(1000 * (time.perf_counter() - start), 3)
            rows.append(row)
        return dict(rows=rows, status="component", environment={"sqlite": sqlite3.sqlite_version})
    finally:
        db.close()


def external(data, variant, number, adapter):
    if not adapter:
        return dict(status="unavailable", reason="缺少独立环境适配器", rows=[])
    request = dict(variant=variant, run=number, reset=True, history=data["history"],
                   probes=[{k: v for k, v in c.items() if k not in ("expected", "kind")} for c in data["cases"]])
    try:
        process = subprocess.run([str(adapter)], input=encode(request), capture_output=True,
                                 timeout=7200, check=True)
        result = json.loads(process.stdout)
        if not isinstance(result, dict) or not isinstance(result.get("rows"), list):
            raise ValueError("invalid adapter response")
        return dict(status="external", rows=result["rows"], environment=result.get("environment", {}),
                    evidence=result.get("evidence", {}))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return dict(status="error", reason=type(exc).__name__, rows=[])


def _publish(path, contents):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        stream.write(contents)
    try:
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def _complete(result, expected_ids):
    rows = result["rows"]
    return (result["status"] in ("component", "external") and len(rows) == len(expected_ids)
            and all(isinstance(row, dict) and not row.get("error") for row in rows)
            and {row.get("id") for row in rows} == expected_ids)


def _resume(path, active_plan, manifest, tasks, expected_ids):
    previous = json.loads(path.read_bytes())
    if previous.get("plan") != active_plan or previous.get("digest") != manifest["digest"]:
        raise ValueError("原回放的数据、适配器、执行配置或轮数已经变更")
    reusable, seen = {}, set()
    for entry in previous["runs"]:
        name = entry["name"]
        if Path(name).name != name:
            raise ValueError("回放记录路径无效")
        raw = (path.parent / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != entry["hash"]:
            raise ValueError("已有回放记录与原清单不一致")
        result = json.loads(raw)
        task = result["variant"], result["number"]
        if result["digest"] != manifest["digest"] or task not in tasks or task in seen:
            raise ValueError("已有回放记录与原清单不一致")
        seen.add(task)
        # Keep scored failures and any returned observations in the active manifest.
        if result["status"] in ("external", "component") or result["rows"]:
            reusable[task] = (entry, _complete(result, expected_ids))
    return reusable


def run(dataset, out, variants, runs, adapter=None, *, jobs=1, resume=False, execution_key=None):
    if (runs < 1 or jobs < 1 or not variants or len(set(variants)) != len(variants)
            or set(variants) - {"component", "hermes", "off", "on"}):
        raise ValueError("无效的运行参数")
    if resume and not execution_key:
        raise ValueError("续跑需提供与首次执行相同的候选版本和环境标识")
    data = load(dataset)
    digest = hashlib.sha256(encode(data)).hexdigest()
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    plan = dict(variants=list(variants), rounds=runs, execution_key=execution_key,
                adapter=hashlib.sha256(Path(adapter).read_bytes()).hexdigest() if adapter else None)
    manifest = dict(dataset=str(Path(dataset).resolve()), digest=digest, plan=plan, runs=[])
    manifest_path = out / "manifest.json"
    tasks = [(variant, number) for variant in variants for number in range(1, runs + 1)]
    expected_ids = {case["id"] for case in data["cases"]}
    reusable = _resume(manifest_path, plan, manifest, tasks, expected_ids) if resume else {}
    entries = {task: entry for task, (entry, _) in reusable.items()}
    passed = {task for task, (_, complete) in reusable.items() if complete}

    def checkpoint():
        manifest["runs"] = [entries[task] for task in tasks if task in entries]
        _publish(manifest_path, encode(manifest))

    def execute(task):
        variant, number = task
        return component(data) if variant == "component" else external(data, variant, number, adapter)

    def record(task, result):
        variant, number = task
        raw = encode(dict(result, variant=variant, number=number, digest=digest))
        checksum = hashlib.sha256(raw).hexdigest()
        path = out / f"{variant}-{number}.json"
        if path.exists() and path.read_bytes() != raw:
            path = out / f"{variant}-{number}-{checksum}.json"
        _publish(path, raw)
        entries[task] = dict(name=path.name, hash=checksum)
        if _complete(result, expected_ids):
            passed.add(task)
        checkpoint()

    pending = [task for task in tasks if task not in entries]
    if jobs == 1 or len(pending) < 2:
        for task in pending:
            record(task, execute(task))
    else:
        with ThreadPoolExecutor(max_workers=min(jobs, len(pending))) as pool:
            running = {pool.submit(execute, task): task for task in pending}
            for future in as_completed(running):
                record(running[future], future.result())
    return len(passed) == len(tasks)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--variants", default="hermes,off,on")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--adapter", type=Path)
    parser.add_argument("--jobs", type=int, default=1, help="仅在适配器为各轮提供独立环境时并行")
    parser.add_argument("--execution-key", help="固定候选版本、模型、参数和环境的标识")
    parser.add_argument("--resume", action="store_true", help="续跑当前清单中尚未完成的轮次")
    args = parser.parse_args()
    raise SystemExit(0 if run(args.dataset, args.out, args.variants.split(","), args.runs, args.adapter,
                              jobs=args.jobs, execution_key=args.execution_key, resume=args.resume) else 1)
