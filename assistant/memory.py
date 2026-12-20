"""Account-scoped, evidence-backed memory. The caller owns the SQLite transaction."""
import hashlib
import re
import uuid

from .memory_rules import classify, month, normalize, private, profile_terms, sanitize, stamp, terms


_SCHEMA = """
CREATE TABLE IF NOT EXISTS pa_mem_sources(
 account TEXT NOT NULL, source_id TEXT NOT NULL, cid TEXT NOT NULL, role TEXT NOT NULL,
 at TEXT NOT NULL, received_at TEXT DEFAULT CURRENT_TIMESTAMP, blocked INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(account,source_id));
CREATE TABLE IF NOT EXISTS pa_mem_alias(
 account TEXT NOT NULL, alias TEXT NOT NULL, source_id TEXT NOT NULL, PRIMARY KEY(account,alias));
CREATE TABLE IF NOT EXISTS pa_mem_rules(
 account TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL, PRIMARY KEY(account,kind,key));
CREATE TABLE IF NOT EXISTS pa_mem_full_digest(
 account TEXT NOT NULL, source_id TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(account,source_id));
CREATE TABLE IF NOT EXISTS pa_mem_epoch(
 account TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pa_mem_facts(
 account TEXT NOT NULL, id TEXT NOT NULL, source_id TEXT NOT NULL, text TEXT NOT NULL,
 kind TEXT NOT NULL, scope TEXT NOT NULL, slot TEXT NOT NULL, valid_from REAL NOT NULL,
 valid_to REAL, expires REAL, verified_at TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
 PRIMARY KEY(account,id), UNIQUE(account,source_id),
 FOREIGN KEY(account,source_id) REFERENCES pa_mem_sources(account,source_id));
CREATE INDEX IF NOT EXISTS pa_mem_timeline ON pa_mem_facts(account,slot,valid_from);
CREATE INDEX IF NOT EXISTS pa_mem_recency ON pa_mem_facts(account,valid_from);
CREATE INDEX IF NOT EXISTS pa_mem_recorded ON pa_mem_sources(account,julianday(at));
CREATE TABLE IF NOT EXISTS pa_mem_terms(
 account TEXT NOT NULL, term TEXT NOT NULL, id TEXT NOT NULL, PRIMARY KEY(account,term,id),
 FOREIGN KEY(account,id) REFERENCES pa_mem_facts(account,id) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS pa_mem_reverse ON pa_mem_terms(account,id);
CREATE INDEX IF NOT EXISTS pa_mem_cid ON pa_mem_sources(account,cid);
"""


def initialize(db):
    for statement in _SCHEMA.split(";"):
        if statement.strip():
            db.execute(statement)


def epoch(db, account):
    row = db.execute("SELECT value FROM pa_mem_epoch WHERE account=?", (account,)).fetchone()
    return row[0] if row else 0


def _canonical(db, account, source_id):
    row = db.execute("SELECT source_id FROM pa_mem_alias WHERE account=? AND alias=?",
                     (account, source_id)).fetchone()
    return row[0] if row else source_id


def alias(db, account, source_id, alias_id):
    source_id = _canonical(db, account, source_id)
    if not db.execute("SELECT 1 FROM pa_mem_sources WHERE account=? AND source_id=?",
                      (account, source_id)).fetchone():
        raise ValueError("来源不存在")
    if source_id == _canonical(db, account, alias_id):
        return
    if db.execute("SELECT 1 FROM pa_mem_sources WHERE account=? AND source_id=?",
                  (account, alias_id)).fetchone():
        raise ValueError("来源已绑定")
    db.execute("INSERT INTO pa_mem_alias VALUES(?,?,?)", (account, alias_id, source_id))


def _fingerprint(account, text):
    return hashlib.sha256((account + "\0" + normalize(text)).encode()).hexdigest()


def forbidden(db, account, cid, source_id, text):
    if not sanitize(text) or private(text):
        return True
    sid = _canonical(db, account, source_id)
    return bool(db.execute("""SELECT 1 FROM pa_mem_rules WHERE account=? AND
        ((kind='cid' AND key=?) OR (kind='digest' AND key=?))
        UNION ALL SELECT 1 FROM pa_mem_sources s WHERE account=? AND source_id=? AND blocked=1
          AND NOT EXISTS (SELECT 1 FROM pa_mem_facts f WHERE f.account=s.account AND f.source_id=s.source_id
                          AND f.revision>1 AND f.text=?)
        UNION ALL SELECT 1 FROM pa_mem_facts WHERE account=? AND source_id=? AND valid_to IS NOT NULL""",
        (account, cid, _fingerprint(account, text), account, sid, text, account, sid)).fetchone())


def _bump(db, account):
    db.execute("""INSERT INTO pa_mem_epoch VALUES(?,1)
                  ON CONFLICT(account) DO UPDATE SET value=value+1""", (account,))


def invalidate(db, account, source_id):
    """Invalidate one deleted source without invalidating independent evidence."""
    sid = _canonical(db, account, source_id)
    db.execute("UPDATE pa_mem_sources SET blocked=1 WHERE account=? AND source_id=?", (account, sid))
    db.execute("""DELETE FROM pa_mem_terms WHERE account=? AND id IN
                  (SELECT id FROM pa_mem_facts WHERE account=? AND source_id=?)""", (account, account, sid))
    db.execute("DELETE FROM pa_mem_facts WHERE account=? AND source_id=?", (account, sid))
    db.execute("DELETE FROM pa_mem_full_digest WHERE account=? AND source_id=?", (account, sid))
    _bump(db, account)


def _index(db, account, mid, text, slot, scope):
    keys = terms(text[:1000])
    if slot.startswith(("style:", "format:")):
        keys.add("profile:" + scope)
    if slot == "home":
        keys.add("@home")
    db.executemany("INSERT INTO pa_mem_terms VALUES(?,?,?)",
                   ((account, token, mid) for token in keys))


def rebuild(db, account):
    db.execute("DELETE FROM pa_mem_terms WHERE account=?", (account,))
    for row in db.execute("SELECT id,text,slot,scope FROM pa_mem_facts WHERE account=?", (account,)):
        _index(db, account, *row)


def _timeline(db, account, slot):
    if not slot:
        return
    rows = db.execute("""SELECT id,valid_from FROM pa_mem_facts WHERE account=? AND slot=?
                         ORDER BY valid_from DESC,rowid DESC""", (account, slot)).fetchall()
    end = None
    for mid, start in rows:
        db.execute("UPDATE pa_mem_facts SET valid_to=? WHERE account=? AND id=?", (end, account, mid))
        end = start


def ingest(db, account, cid, source_id, role, text, at):
    if role not in ("user", "assistant") or not (account and cid and source_id):
        return
    sid = _canonical(db, account, source_id)
    blocked = forbidden(db, account, cid, sid, text)
    added = db.execute("""INSERT OR IGNORE INTO pa_mem_sources(account,source_id,cid,role,at,blocked)
                          VALUES(?,?,?,?,?,?)""", (account, sid, cid, role, at, int(blocked)))
    if not added.rowcount or blocked:
        return
    clean = sanitize(text)
    info = classify(clean, role)
    if not info:
        return
    kind, scope, slot, clue = info
    recorded = stamp(at)
    start = month(clean, recorded) if slot == "home" else recorded
    expires = recorded.timestamp() + 14 * 86400 if clue else None
    if clue:
        slot = ""
    mid = uuid.uuid4().hex
    if len(clean) > 2000:
        db.execute("INSERT INTO pa_mem_full_digest VALUES(?,?,?)", (account, sid, _fingerprint(account, clean)))
    db.execute("""INSERT INTO pa_mem_facts(account,id,source_id,text,kind,scope,slot,
                  valid_from,expires,verified_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
               (account, mid, sid, clean[:2000], kind, scope, slot, start.timestamp(), expires, at))
    _index(db, account, mid, clean, slot, scope)
    _timeline(db, account, slot)
    return mid


_FIELDS = """f.id,f.text,f.source_id,s.cid,s.at,s.role,f.kind,f.scope,f.slot,
             f.valid_from,f.valid_to,f.verified_at,f.expires,f.revision"""
_JOIN = """pa_mem_facts f JOIN pa_mem_sources s ON s.account=f.account AND s.source_id=f.source_id"""
_CURRENT = """f.account=? AND f.valid_from<=? AND (f.valid_to IS NULL OR f.valid_to>?)
              AND (f.expires IS NULL OR f.expires>?)"""


def _public(row):
    result = dict(row)
    result["basis"] = ("用户纠正" if result["revision"] > 1 else "来自记录" if result["role"] != "user"
                       else "待核实" if result["expires"] else "用户明确说明")
    result["subject"] = "用户" if result["role"] == "user" else "助理"
    return result


def iter_current(db, account, now, *, since=None, limit=None):
    """Read only the requested display window. Keep effective dates separate from record dates."""
    if limit is not None and (type(limit) is not int or limit < 0):
        raise ValueError("记忆条数无效")
    t = stamp(now).timestamp()
    args = [account,t,t,t]
    sql = f"SELECT {_FIELDS} FROM {_JOIN} WHERE {_CURRENT}"
    if since is not None:
        sql += " AND julianday(s.at) BETWEEN julianday(?) AND julianday(?)"
        args.extend([stamp(since).isoformat(), stamp(now).isoformat()])
    sql += " ORDER BY f.valid_from DESC,f.rowid DESC"
    if limit is not None:
        sql += " LIMIT ?"
        args.append(limit)
    for row in db.execute(sql, args):
        yield _public(row)


def listing(db, account, now, *, limit=None):
    return list(iter_current(db, account, now, limit=limit))


def evidence(db, account, memory_id, now):
    t = stamp(now).timestamp()
    row = db.execute(f"SELECT {_FIELDS} FROM {_JOIN} WHERE f.account=? AND f.id=? AND "
                     "(f.expires IS NULL OR f.expires>?)", (account, memory_id, t)).fetchone()
    if not row:
        raise ValueError("记忆不存在")
    return _public(row)


def recall(db, account, query, now, limit=6):
    q = normalize(query)[:1000]
    profiles = profile_terms(q)
    if profiles is None or not sanitize(query) or limit <= 0:
        return []
    clock = stamp(now)
    end = month(q, clock, end=True)
    t = min(clock.timestamp(), end.timestamp() - 0.001) if end != clock else clock.timestamp()
    tokens = terms(q)
    # Product, order and document identifiers are stronger than generic topic words.
    references = {word for word in tokens if word.isascii() and len(word) >= 5
                  and re.search("[a-z]", word) and re.search("[0-9]", word)}
    keys = sorted((references or tokens) | profiles)[:200]
    if not keys:
        return []
    placeholders = ",".join("?" for _ in keys)
    include_answers = bool(re.search(r"你(?:说|建议|写)|之前的回答|your answer", q))
    project = re.search(r"([a-z0-9_-]+|[\u4e00-\u9fff]{2})项目", q)
    candidates = db.execute(f"""SELECT {_FIELDS},COUNT(*) AS hits FROM pa_mem_terms k
         CROSS JOIN pa_mem_facts f ON f.account=k.account AND f.id=k.id
         JOIN pa_mem_sources s ON s.account=f.account AND s.source_id=f.source_id
         WHERE {_CURRENT} AND (s.role='user' OR ?) AND k.account=? AND k.term IN ({placeholders})
         GROUP BY f.account,f.id ORDER BY hits DESC,f.valid_from DESC,f.rowid DESC LIMIT 40""",
        (account, t, t, clock.timestamp(), include_answers, account, *keys))
    ranked = []
    required = tokens & {"@quote", "@payment", "@home"}
    for row in candidates:
        item = _public(row)
        slot, scope = item["slot"], item["scope"]
        if slot.startswith(("style:", "format:")):
            project_match = profiles and scope.endswith("项目预算") and scope in q
            if ("profile:" + scope not in profiles and not project_match) or required:
                continue
            score = 6 if project_match else 2 if scope == "global" else 4
        else:
            matches = terms(item["text"]) & tokens
            if slot == "home" and "@home" in tokens:
                matches.add("@home")
            if required - matches or not matches or (references and not references.intersection(matches)):
                continue
            if project and project[1] not in ("这个", "那个", "已有", "既有", "我的", "我们", "之前", "上个", "一份") and project[1] not in normalize(item["text"]):
                continue
            score = sum(3 if w.startswith("@") or w.isascii() else 2 for w in matches)
        ranked.append((score, item))
    ranked.sort(key=lambda pair: -pair[0])
    chosen, seen = [], set()
    named = re.search(r"给([\u4e00-\u9fff]{2,3}?)(?:什么|哪|发|了|的|送)", q)
    if named:
        ranked = [(s, r) for s, r in ranked if named[1] in r["text"]]
        ranked = [(s, r) for s, r in ranked if s == ranked[0][0]]
    budget = 1200
    for _, item in ranked:
        family = item["slot"].partition(":")[0]
        if family and family in seen:
            continue
        seen.add(family)
        item["ambiguous"] = bool(named and len(ranked) > 1)
        item["text"] = item["text"][:min(500, budget)]
        budget -= len(item["text"])
        chosen.append(item)
        if len(chosen) == min(limit, 40) or budget <= 0:
            break
    return chosen


def command(db, account, action, target_id, payload, now):
    if not account or not isinstance(target_id, str) or not target_id.strip():
        raise ValueError("标识无效")
    if action == "disable_source":
        has_ledger = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='conversations'").fetchone()
        if has_ledger and not db.execute("SELECT 1 FROM conversations WHERE account=? AND id=?",
                                         (account, target_id)).fetchone():
            raise ValueError("会话不存在")
        db.execute("INSERT OR IGNORE INTO pa_mem_rules VALUES(?,'cid',?)", (account, target_id))
        rows = db.execute(f"SELECT {_FIELDS} FROM {_JOIN} WHERE f.account=? AND s.cid=?",
                          (account, target_id)).fetchall()
    elif action in ("forget", "correct"):
        fact = evidence(db, account, target_id, now)
        if isinstance(payload, dict) and payload.get("revision", fact["revision"]) != fact["revision"]:
            raise ValueError("记忆版本已变更，请刷新")
        rows = db.execute(f"""SELECT {_FIELDS} FROM {_JOIN} WHERE f.account=? AND
            (f.text=? OR (f.slot<>'' AND f.slot=? AND ?='forget'))""",
            (account, fact["text"], fact["slot"], action)).fetchall()
        # Invalidate generated restatements; an answer is not independent evidence.
        echoes = db.execute(f"""SELECT {_FIELDS} FROM {_JOIN} WHERE f.account=? AND s.role='assistant'""",
                            (account,)).fetchall()
        fragments = {re.sub(r"^(?:请记住|记住|我的|我|你的|你)+", "", r["text"]).strip("。.!！") for r in rows}
        ids = {r["id"] for r in rows}
        rows = list(rows) + [r for r in echoes if r["id"] not in ids and
                             any(len(piece) >= 3 and piece in r["text"] for piece in fragments)]
        if action == "correct":
            text = sanitize(payload.get("text")) if isinstance(payload, dict) else ""
            if not text or len(text) > 2000:
                raise ValueError("纠正内容无效")
    else:
        raise ValueError("不支持的记忆操作")
    for row in rows:
        mid = row["id"]
        if action != "disable_source":
            db.execute("INSERT OR IGNORE INTO pa_mem_rules VALUES(?,'digest',?)",
                       (account, _fingerprint(account, row["text"])))
            db.execute("""INSERT OR IGNORE INTO pa_mem_rules SELECT account,'digest',digest
                          FROM pa_mem_full_digest WHERE account=? AND source_id=?""", (account, row["source_id"]))
        db.execute("DELETE FROM pa_mem_full_digest WHERE account=? AND source_id=?", (account, row["source_id"]))
        db.execute("UPDATE pa_mem_sources SET blocked=1 WHERE account=? AND source_id=?",
                   (account, row["source_id"]))
        db.execute("DELETE FROM pa_mem_terms WHERE account=? AND id=?", (account, mid))
        if action == "correct" and mid == target_id:
            info = classify(text, "user")
            kind, scope, slot = info[:3] if info else (row["kind"], row["scope"], row["slot"])
            db.execute("""UPDATE pa_mem_facts SET text=?,kind=?,scope=?,slot=?,verified_at=?,
                          expires=NULL,revision=revision+1 WHERE account=? AND id=?""",
                       (text, kind, scope, slot, now, account, mid))
            _index(db, account, mid, text, slot, scope)
            _timeline(db, account, slot)
        else:
            db.execute("DELETE FROM pa_mem_facts WHERE account=? AND id=?", (account, mid))
    _bump(db, account)
    return {"action": action, "id": target_id, "privacy_epoch": epoch(db, account),
            "source_ids": [r["source_id"] for r in rows], "retained_chat": True}
