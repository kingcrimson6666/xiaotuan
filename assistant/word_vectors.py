"""Optional CPU-only retrieval. Raw text never leaves the caller or this process."""
import hashlib
import math
import os
import re
import sqlite3
from collections import Counter
from contextlib import closing
from functools import lru_cache
from pathlib import Path

DIMS = 128
_STOP = set(("我们 你们 他们 自己 已经 需要 之前 以前 上次 当时 这次 上回 最近 之前 那个 什么 "
             "哪个 哪里 怎么 如何 以后 后来 应该 时候 时间 地方 东西 上面 里面 名字 是否 "
             "给我 一下 有关 这个 那个 我的 负责 喜欢 还有 有人 平时 每次 经常 一般 其中 "
             "整个 关于 情况 项目 目前 使用 问题 多少 之前 记得 知道 进行 采用 帮忙 可以").split())


@lru_cache(maxsize=1)
def _verified(location, expected):
    if not location or not re.fullmatch(r"[0-9a-f]{64}", expected):
        return None
    try:
        path = Path(location)
        if not path.is_absolute() or not path.is_file() or path.stat().st_size > 16 * 1024 ** 2:
            return None
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
        if digest.hexdigest() != expected:
            return None
        uri = path.as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            metadata = dict(db.execute("SELECT name,value FROM metadata"))
            if metadata.get("format") == "xt-word-v1" and metadata.get("dimensions") == str(DIMS):
                return uri, expected
    except (OSError, sqlite3.Error, ValueError):
        pass
    return None


def model():
    return _verified(os.environ.get("PA_WORD_MODEL", ""), os.environ.get("PA_WORD_MODEL_SHA256", ""))


def _parts(text):
    for phrase in re.findall(r"[\u3400-\u9fff]{2,}", text[:400]):
        for i in range(len(phrase) - 1):
            for n in range(2, min(len(phrase) - i, 4) + 1):
                term = phrase[i:i+n]
                if term not in _STOP:
                    yield term


def encode(text, selected):
    """Mean-pool a static projection. Only the public word table is ever cached."""
    terms = list(dict.fromkeys(_parts(text)))[:384]
    if not terms or not selected:
        return None
    try:
        with closing(sqlite3.connect(selected[0], uri=True, timeout=.005)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA cache_size=-384")
            sql = "SELECT token,vec FROM word WHERE token IN (" + ",".join("?" * len(terms)) + ")"
            words = [(word, blob) for word, blob in db.execute(sql, terms)
                     if isinstance(blob, bytes) and len(blob) == DIMS]
    except sqlite3.Error:
        return None
    if not words:
        return None
    accum = [0.0] * DIMS
    for word, blob in words[:72]:
        weight = math.sqrt(len(word) - 1)
        for i, value in enumerate(memoryview(blob).cast("b")):
            accum[i] += weight * value
    norm = math.sqrt(sum(x*x for x in accum))
    return bytes(round(127*x / norm) % 256 for x in accum) if norm else None


def _buckets(blob, count):
    values = memoryview(blob).cast("b")
    for i in sorted(range(DIMS), key=lambda n: -abs(values[n]))[:count]:
        yield f"v:{i}:{int(values[i] < 0)}"


def index(db, account, mid, text):
    selected = model()
    vector = encode(text, selected)
    if not vector:
        return ()
    db.execute("INSERT OR REPLACE INTO pa_mem_vectors VALUES(?,?,?,?)", (account, mid, selected[1], vector))
    return tuple(_buckets(vector, 8))


def postings(db, account, key):
    return [r[0] for r in db.execute("""SELECT id FROM pa_mem_terms
        WHERE account=? AND term=? ORDER BY rowid DESC LIMIT 160""", (account, key))]


def similar(db, account, query):
    """Bound both cosine work and the shortlist. A hit is never permission to read a fact."""
    selected = model()
    vector = encode(query, selected)
    if not vector:
        return {}
    try:
        rows = db.execute("SELECT id,code FROM pa_mem_vectors WHERE account=? AND model=? LIMIT 513",
                          (account, selected[1])).fetchall()
        if len(rows) > 512:
            # Probe extra signed dimensions at query time to trade CPU for recall.
            shared = Counter()
            for probe in _buckets(vector, 12):
                shared.update(postings(db, account, probe))
            if not shared:
                return {}
            mids = [mid for mid, _ in shared.most_common(320)]
            marks = ",".join("?" for _ in mids)
            rows = db.execute(f"""SELECT id,code FROM pa_mem_vectors
                WHERE account=? AND model=? AND id IN ({marks})""", (account, selected[1], *mids))
    except sqlite3.OperationalError:
        # During a rolling upgrade the read-only relay may briefly see the old schema.
        return {}
    unit = memoryview(vector).cast("b")
    a = sum(x*x for x in unit)
    ranked = {}
    for mid, blob in rows:
        if not isinstance(blob, bytes) or len(blob) != DIMS:
            continue
        values = memoryview(blob).cast("b")
        norm = math.sqrt(a * sum(x*x for x in values))
        cosine = sum(x*y for x, y in zip(unit, values)) / norm if norm else 0
        if cosine >= .30:
            ranked[mid] = cosine
    return dict(sorted(ranked.items(), key=lambda pair: -pair[1])[:24])
