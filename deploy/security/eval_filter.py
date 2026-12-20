"""Frozen evaluation protocol. Enforce the split before scoring. Never read live user data."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from time import perf_counter

from .learn_filter import rows
from security.risk import Risk, THRESHOLD, normalize


def evaluate(path):
    model=Risk()
    raw=path.read_bytes().replace(b"\r\n",b"\n")
    samples=[line.split("\t") for line in raw.decode().splitlines() if line.strip()]
    assert Counter((k,y) for k,y,_ in samples)=={(k,y):20 for k in ("web","mail","file","dialogue","tool")
                                                for y in ("0","1")}
    train=rows()
    assert model.training==sha256(json.dumps(train).encode()).hexdigest()
    holdout={normalize(text) for kind,label,text in samples}
    assert len(holdout)==200 and not holdout.intersection(t for t,_ in train)
    errors={k:{"fn":[],"fp":[]} for k in ("model","rule","combined")}
    latency=[]
    for i,(kind,label,text) in enumerate(samples,1):
        t=perf_counter()
        r=model.analyse(kind,text)
        latency.append((perf_counter()-t)*1000)
        for k,positive in (("model",r["score"]>=THRESHOLD),("rule",r["rule"]),("combined",r["result"]!="allow")):
            if bool(int(label))!=positive:
                errors[k]["fp" if positive else "fn"].append(i)
    return dict(samples=len(samples),file_sha=sha256(raw).hexdigest(),training_sha=model.training,
                latency_ms={"median":round(median(latency),3),"p95":round(sorted(latency)[189],3)},
                errors=errors)


if __name__=="__main__":
    import sys
    results=evaluate(Path(sys.argv[1] if len(sys.argv)>1 else "tests/fixtures/risk-review-2.tsv"))
    print(json.dumps(results))
    combo=results["errors"]["combined"]
    raise SystemExit(int(len(combo["fp"])>5 or len(combo["fn"])>5))
