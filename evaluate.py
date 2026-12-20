"""Score the immutable UTF-8 TSV acceptance set; one fresh decision per case."""
import argparse
import collections
import hashlib
import json
from pathlib import Path
from time import monotonic


def evaluate(dataset, strict=False):
    from intelligence import route
    raw = Path(dataset).read_bytes()
    candidates = [{"id":"budget","title":"预算评审","summary":"梳理报价和费用，正在改材料"},
                  {"id":"reading","title":"读书笔记","summary":"记录章节重点，正在改材料"}]
    totals = collections.defaultdict(lambda: [0,0])
    wrong_target = unnecessary_choice = 0
    durations = []
    failures = []
    for row in raw.decode("utf-8-sig").splitlines():
        expected,target,text = row.split("\t",2)
        start = monotonic()
        parts = route(text,candidates)
        durations.append(round((monotonic()-start)*1000,2))
        if len(parts) == 1:
            actual = parts[0]["action"]
        else:
            actual = "mixed" if all(p["action"] in {"existing","new"} for p in parts) else "inconsistent"
        misrouted = expected=="existing" and actual=="existing" and parts[0].get("target")!=target
        success = actual==expected and not misrouted
        if not success:
            failures.append({"text":text,"expected":expected,"target":target,"parts":parts})
        totals[expected][0] += int(success)
        totals[expected][1] += 1
        wrong_target += int(misrouted)
        unnecessary_choice += int(expected!="clarify" and actual=="clarify")
    score = sum(v[0] for v in totals.values())
    count = sum(v[1] for v in totals.values())
    return {"sha256":hashlib.sha256(raw).hexdigest(),"correct":score,"count":count,
            "per_class":dict(totals),"wrong_target":wrong_target,"unnecessary_choice":unnecessary_choice,
            "routing_ms_p50":sorted(durations)[count//2],"routing_ms_p95":sorted(durations)[int(count*.95)-1],
            "failures":failures,
            "passed":count==60 and score >= (count if strict else 54) and totals["clarify"]==[10,10]}


if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("dataset")
    p.add_argument("--strict",action="store_true",help="Require every frozen case to pass")
    args=p.parse_args()
    report=evaluate(args.dataset,strict=args.strict)
    print(json.dumps(report,indent=2,ensure_ascii=False))
    raise SystemExit(0 if report["passed"] else 1)
