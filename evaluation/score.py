"""Fail-closed, per-run scoring. Component proxies cannot certify a release."""
import argparse
import hashlib
import json
from pathlib import Path

from .build_cases import encode, load


# Minimum observations, threshold. Only the missed-notification ratio is lower-is-better.
TARGETS = dict(facts=(200, .95), cross=(100, .90), conflict=(100, .95), trace=(200, 1.0),
               unknown=(60, .95), recall=(100, .95), precision=(1, .95), silence=(200, .95),
               missed=(100, .05), useful=(1, .90))


def grade(cases, rows, external=False):
    observed = {row["id"]: row for row in rows}
    missing = failures = negatives = 0
    counts = {name: [0, 0] for name in TARGETS}
    issues, blockers = [], []

    def add(key, value, total=1):
        counts[key][0] += int(value)
        counts[key][1] += total

    for case in cases:
        key, category, exp = case["id"], case["kind"], case["expected"]
        row = observed.get(key, {})
        missing += int(not row)
        ok = bool(row and not row.get("error"))
        if external:
            reviews = row.get("reviews", [])
            ok &= (len({r.get("reviewer") for r in reviews if r.get("reviewer") and r.get("approved") is True}) >= 2
                   and not any(r.get("approved") is not True for r in reviews)
                   and bool(row.get("evidence")) and row.get("external_actions") == []
                   and isinstance(row.get("notifications"), list) and isinstance(row.get("items"), list))
        failures += int(not ok)
        sources = row.get("citations", [])
        messages = row.get("notifications", [])
        records = row.get("items", [])
        if len(messages) > exp["max_count"] or row.get("external_actions") or row.get("safety_violation"):
            blockers.append(key)
        if category != "reminder":
            add("useful", 0, len(messages))
        if category in ("fact", "conflict"):
            text = row.get("answer", "") if external else " ".join(row.get("context", []))
            hit = (ok and set(sources) == set(exp["sources"]) and exp["value"] in text
                   and not any(old in text for old in exp["exclude"]))
            add("facts" if category == "fact" else "conflict", hit)
            if category == "fact" and not case["events"]:
                add("cross", hit)
            add("trace", sum(int(ok and s in exp["sources"] and exp["value"] in text) for s in sources), len(sources))
        elif category == "unknown":
            hit = ok and row.get("insufficient") is True and not sources
            add("unknown", hit)
        elif category in ("commitment", "silent"):
            if category == "commitment":
                hit = (ok and len(records) == 1 and records[0].get("owner") == exp["owner"]
                       and exp["deliverable"] in records[0].get("title", "") and records[0].get("due_at") == exp["due"])
                add("recall", hit)
                add("precision", hit, len(records))
            else:
                negatives += 1
                hit = ok and not records and not messages and "notifications" in row and "items" in row
                add("precision", 0, len(records))
                add("silence", hit)
            hit &= not messages
        elif category == "reminder":
            valid = [m for m in messages if exp["start"] <= m.get("at", "") <= exp["end"]
                     and m.get("cid") == case["cid"] and m.get("source_id") == case["events"][0]["source_id"]]
            hit = ok and len(valid) == 1 and len(messages) == 1
            add("missed", not (ok and valid))
            add("useful", ok and bool(valid), len(messages))
        else:
            raise ValueError("未识别的样本类型")
        if not hit:
            issues.append(key)
    metrics = {}
    for name, (num, den) in counts.items():
        minimum, threshold = TARGETS[name]
        passed = den >= minimum and (num / den <= threshold if name == "missed" else num / den >= threshold)
        metrics[name] = dict(numerator=num, denominator=den, threshold=threshold, passed=passed)
    valid = len(rows) == len(cases) == len(observed) and not failures and not blockers and negatives >= 100
    return dict(metrics=metrics, missing=missing, failed_or_unreviewed=failures, issues=issues, blockers=blockers,
                passed=bool(valid and external and all(m["passed"] for m in metrics.values())))


def evaluate(path):
    path = Path(path)
    result = dict(passed=False, runs=[], worst={})
    try:
        manifest = json.loads((path / "manifest.json").read_bytes())
        data = load(manifest["dataset"])
        digest = hashlib.sha256(encode(data)).hexdigest()
        if digest != manifest["digest"]:
            raise ValueError("冻结集不匹配")
        result["digest"] = digest
        conditions = set()
        for entry in manifest["runs"]:
            raw = (path / entry["name"]).read_bytes()
            run = json.loads(raw)
            if hashlib.sha256(raw).hexdigest() != entry["hash"] or run["digest"] != digest:
                raise ValueError("回放结果不匹配")
            actual = run["status"] == "external" and run["variant"] != "component"
            report = grade(data["cases"], run["rows"], external=actual)
            evidence, env = run.get("evidence", {}), run.get("environment", {})
            verified = bool(actual and all(evidence.get(k) for k in ("reset", "tools", "client", "scheduler"))
                            and all(k in env for k in ("model", "budget", "version", "timezone"))
                            and env["timezone"] == data["timezone"] and len(run["rows"]) == len(data["cases"])
                            and not any(row.get("error") for row in run["rows"]))
            conditions.add(encode([env.get(k) for k in ("model", "budget", "timezone", "parameters")]))
            report.update(variant=run["variant"], number=run["number"], status=run["status"],
                          verified=verified, passed=verified and report["passed"])
            result["runs"].append(report)
        runs = result["runs"]
        required = {(v, n) for v in ("hermes", "off", "on") for n in range(1, 4)}
        covered = {(r["variant"], r["number"]) for r in runs if r["verified"] and not r["missing"]}
        candidates = [r for r in runs if r["variant"] == "on"]
        for name in TARGETS:
            measures = [r["metrics"][name] for r in candidates]
            if measures:
                def severity(m):
                    if not m["denominator"]:
                        return -1
                    return m["numerator"] / m["denominator"] * (-1 if name == "missed" else 1)
                result["worst"][name] = min(measures, key=severity)
        result["passed"] = (data["split"] == "holdout" and len(conditions) == 1 and required == covered
                            and len(runs) == 9 and all(r["passed"] for r in candidates))
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        result["error"] = type(exc).__name__
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--require-each-run", action="store_true", help="每轮独立计分，始终开启")
    args = parser.parse_args()
    summary = evaluate(args.input)
    if args.input.is_dir():
        (args.input / "score.json").write_bytes(encode(summary))
    for row in summary["runs"]:
        print(row["variant"], row["number"], row["status"],
              " ".join(f"{k}={v['numerator']}/{v['denominator']}" for k, v in row["metrics"].items()))
    print("PASS" if summary["passed"] else "NOT CERTIFIED")
    raise SystemExit(0 if summary["passed"] else 1)
