"""Account-scoped, evidence-backed memory. The caller owns the SQLite transaction."""
import hashlib
import heapq
import math
from bisect import bisect_right
from collections import Counter
from datetime import datetime
import re
import uuid

from . import memory_facets, word_vectors
from .memory_rules import (calendar_start, classify, events_in_period, normalize, periods, private, profile_terms, report_surface,
                           move_prefix, residence_question, residence_start, sanitize, sensitive, stamp, stated_fact, terms,
                           without_directions)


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
CREATE TABLE IF NOT EXISTS pa_mem_boundaries(
 account TEXT NOT NULL, slot_digest TEXT NOT NULL, at REAL NOT NULL,
 PRIMARY KEY(account,slot_digest,at));
CREATE INDEX IF NOT EXISTS pa_mem_recency ON pa_mem_facts(account,valid_from);
CREATE INDEX IF NOT EXISTS pa_mem_recorded ON pa_mem_sources(account,julianday(at));
CREATE TABLE IF NOT EXISTS pa_mem_terms(
 account TEXT NOT NULL, term TEXT NOT NULL, id TEXT NOT NULL, PRIMARY KEY(account,term,id),
 FOREIGN KEY(account,id) REFERENCES pa_mem_facts(account,id) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS pa_mem_reverse ON pa_mem_terms(account,id);
CREATE INDEX IF NOT EXISTS pa_mem_lookup ON pa_mem_terms(account,term);
CREATE INDEX IF NOT EXISTS pa_mem_cid ON pa_mem_sources(account,cid);
CREATE TABLE IF NOT EXISTS pa_mem_vectors(
 account TEXT NOT NULL, id TEXT NOT NULL, model TEXT NOT NULL, code BLOB NOT NULL,
 PRIMARY KEY(account,id), FOREIGN KEY(account,id) REFERENCES pa_mem_facts(account,id) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS pa_mem_vec_model ON pa_mem_vectors(account,model);
CREATE TABLE IF NOT EXISTS pa_mem_search_version(
 account TEXT PRIMARY KEY, version TEXT NOT NULL);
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


_ENDINGS = "。.!！ \r\n\t"


def _digests(account, text):
    """Match extracted clauses and older exact-text tombstones without saving raw text."""
    value = normalize(text)
    core = value.rstrip(_ENDINGS) or value
    prefix = (account + "\0").encode()
    return tuple(hashlib.sha256(prefix + version.encode()).hexdigest()
                 for version in (value, core, core + "。", core + ".", core + "!"))


def forbidden(db, account, cid, source_id, text, *, as_of=None):
    if not sanitize(text) or private(text):
        return True
    sid = _canonical(db, account, source_id)
    point = stamp(as_of).timestamp() if as_of is not None else None
    return bool(db.execute("""SELECT 1 FROM pa_mem_rules WHERE account=? AND
        ((kind='cid' AND key=?) OR (kind='digest' AND key IN (?,?,?,?,?)))
        UNION ALL SELECT 1 FROM pa_mem_sources s WHERE account=? AND source_id=? AND blocked=1
          AND NOT EXISTS (SELECT 1 FROM pa_mem_facts f WHERE f.account=s.account AND f.source_id=s.source_id
                          AND f.revision>1 AND f.text=?)
        UNION ALL SELECT 1 FROM pa_mem_facts WHERE account=? AND source_id=? AND
          (valid_from>? OR (valid_to IS NOT NULL AND (? IS NULL OR valid_to<=?)))""",
        (account, cid, *_digests(account, text), account, sid, text, account, sid,
         point, point, point)).fetchone())


def _bump(db, account):
    db.execute("""INSERT INTO pa_mem_epoch VALUES(?,1)
                  ON CONFLICT(account) DO UPDATE SET value=value+1""", (account,))


def invalidate(db, account, source_id):
    """Invalidate one deleted source without invalidating independent evidence."""
    sid = _canonical(db, account, source_id)
    for slot, start in db.execute("SELECT slot,valid_from FROM pa_mem_facts WHERE account=? AND source_id=?",
                                  (account, sid)):
        _withdraw(db, account, slot, start)
    db.execute("UPDATE pa_mem_sources SET blocked=1 WHERE account=? AND source_id=?", (account, sid))
    db.execute("""DELETE FROM pa_mem_vectors WHERE account=? AND id IN
                  (SELECT id FROM pa_mem_facts WHERE account=? AND source_id=?)""", (account, account, sid))
    db.execute("""DELETE FROM pa_mem_terms WHERE account=? AND id IN
                  (SELECT id FROM pa_mem_facts WHERE account=? AND source_id=?)""", (account, account, sid))
    db.execute("DELETE FROM pa_mem_facts WHERE account=? AND source_id=?", (account, sid))
    db.execute("DELETE FROM pa_mem_full_digest WHERE account=? AND source_id=?", (account, sid))
    _bump(db, account)


def _index(db, account, mid, text, slot, scope, *, semantic=True):
    keys = terms(text[:1000])
    if slot.startswith(("style:", "format:")):
        keys.add("profile:" + scope)
    if slot == "home":
        keys.add("@home")
    if semantic and not slot.startswith(("style:", "format:")) and not sensitive(text):
        keys.update(memory_facets.facets(text[:1000]))
        if memory_facets.names_meeting(text[:1000]):
            keys.add("event:meeting")
        keys.update(word_vectors.index(db, account, mid, text))
    if not semantic:
        # Generated answers share no posting budget with primary evidence.
        keys = {"answer:" + token for token in keys}
    db.executemany("INSERT INTO pa_mem_terms VALUES(?,?,?)",
                   ((account, token, mid) for token in keys))


def rebuild(db, account):
    # Older databases have no separate withdrawal boundaries. Recover only gaps
    # visible in the retained intervals, without reading a revoked conversation.
    gaps = db.execute("""SELECT slot,valid_to FROM pa_mem_facts f WHERE account=?
        AND slot<>'' AND valid_to IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM pa_mem_facts g WHERE g.account=f.account AND g.slot=f.slot
            AND g.valid_from=f.valid_to)""", (account,))
    for slot, stop in gaps:
        _withdraw(db, account, slot, stop)
    db.execute("DELETE FROM pa_mem_terms WHERE account=?", (account,))
    db.execute("DELETE FROM pa_mem_vectors WHERE account=?", (account,))
    changed = set()
    rows = db.execute("""SELECT f.id,f.text,f.slot,f.scope,s.role,s.at,f.expires,f.valid_from,f.valid_to
        FROM pa_mem_facts f
        JOIN pa_mem_sources s USING(account,source_id) WHERE f.account=? ORDER BY f.rowid""", (account,))
    for mid, text, slot, scope, role, at, expires, previous, stop in rows:
        # Only reclassify already retained durable statements, never raw chats.
        financial = "预算" in text or "报价" in text
        tagged = (not slot or slot.startswith("lead:")) and ("项目" in text or financial)
        tagged = tagged or (not slot and "搬" in text and bool(move_prefix(text)))
        if role == "user" and expires is None and previous != stop and (slot == "home" or tagged):
            info = classify(text, role)
            if info and (info[2].startswith(("lead:", "budget-limit", "computer-budget", "computer-quote"))
                         or (info[2] == "home" and slot in ("", "home"))):
                recorded = stamp(at)
                try:
                    start = _effective(text, recorded, info[2])
                except (ValueError, OverflowError):
                    _index(db, account, mid, text, slot, scope, semantic=True)
                    continue
                # An undated correction retains its original effective date. Never
                # move a historical version past an existing withdrawal boundary.
                begin = previous if start is recorded else start.timestamp()
                if (slot != info[2] or previous != begin) and (stop is None or begin < stop):
                    if slot and slot != info[2]:
                        _withdraw(db, account, slot, previous)
                        changed.add(slot)
                    slot = info[2]
                    db.execute("UPDATE pa_mem_facts SET slot=?,kind=?,valid_from=? WHERE account=? AND id=?",
                               (slot, info[0], begin, account, mid))
                    changed.add(slot)
        _index(db, account, mid, text, slot, scope, semantic=role == "user")
    for slot in changed:
        _timeline(db, account, slot)
    db.execute("INSERT OR REPLACE INTO pa_mem_search_version VALUES(?,?)", (account, _version()))


def _version():
    selected = word_vectors.model()
    return "facets-7:" + (selected[1] if selected else "sparse")


def upgrade(db, account):
    row = db.execute("SELECT version FROM pa_mem_search_version WHERE account=?", (account,)).fetchone()
    if not row or row[0] != _version():
        rebuild(db, account)


def _effective(text, recorded, slot):
    if slot.startswith(("lead:", "budget-limit")):
        return calendar_start(memory_facets.effective_from(text), recorded)
    return residence_start(text, recorded) if slot == "home" else recorded


def _withdraw(db, account, slot, start):
    """A withdrawal ends prior versions, even if they are imported later."""
    if slot:
        db.execute("INSERT OR IGNORE INTO pa_mem_boundaries VALUES(?,?,?)",
                   (account, _fingerprint(account, slot), start))


def _timeline(db, account, slot):
    if not slot:
        return
    cuts = [r[0] for r in db.execute("""SELECT at FROM pa_mem_boundaries
            WHERE account=? AND slot_digest=? ORDER BY at""", (account, _fingerprint(account, slot)))]
    rows = db.execute("""SELECT id,valid_from,valid_to FROM pa_mem_facts WHERE account=? AND slot=?
                         ORDER BY valid_from DESC,rowid DESC""", (account, slot)).fetchall()
    end = None
    for mid, start, previous in rows:
        pos = bisect_right(cuts, start)
        if pos < len(cuts) and (end is None or cuts[pos] < end):
            end = cuts[pos]
        # Do not revive a superseded tie when the winning source disappeared.
        if previous == start and pos and cuts[pos - 1] == start:
            end = start
        if previous != end:
            db.execute("UPDATE pa_mem_facts SET valid_to=? WHERE account=? AND id=?", (end, account, mid))
        end = start


def input_evidence(part, original):
    """Keep the same evidence boundary when a router splits off a conversational postscript."""
    if not original or ("?" not in original and "？" not in original):
        return part
    body = without_directions(original)
    tail = report_surface(body)
    if not tail:
        return part
    # Reapply all checks to the complete turn. Only the fragment containing the report can
    # own it. The full text is used for classification and revocation, never for a grant.
    fact = stated_fact(body).rstrip(_ENDINGS)
    if not fact or fact not in part:
        return None
    if fact in tail:
        # A question may repeat the very same words before the user confirms them.
        fragment = without_directions(part).rstrip(_ENDINGS)
        if not fragment or not body.rstrip(_ENDINGS).endswith(fragment):
            return None
    return original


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
    original = clean
    if role == "user":
        clean = without_directions(clean)
    info = classify(clean, role)
    surface = ""
    if not info and role == "user":
        surface = report_surface(clean)
        clean = stated_fact(clean)
        if not clean:
            return
        info = classify(clean, role)
    if clean != original:
        if (forbidden(db, account, cid, sid, clean)
                or (surface and clean in surface and forbidden(db, account, cid, sid, surface))):
            db.execute("UPDATE pa_mem_sources SET blocked=1 WHERE account=? AND source_id=?", (account, sid))
            return
    if not info:
        return
    kind, scope, slot, clue = info
    recorded = stamp(at)
    try:
        start = _effective(clean, recorded, slot)
    except (ValueError, OverflowError):
        return
    expires = recorded.timestamp() + 14 * 86400 if clue else None
    if clue:
        slot = ""
    mid = uuid.uuid4().hex
    if len(clean) > 2000 or clean != original:
        db.execute("INSERT INTO pa_mem_full_digest VALUES(?,?,?)", (account, sid, _fingerprint(account, original)))
    db.execute("""INSERT INTO pa_mem_facts(account,id,source_id,text,kind,scope,slot,
                  valid_from,expires,verified_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
               (account, mid, sid, clean[:2000], kind, scope, slot, start.timestamp(), expires, at))
    _index(db, account, mid, clean, slot, scope, semantic=role == "user")
    _timeline(db, account, slot)
    return mid


_FIELDS = """f.id,f.text,f.source_id,s.cid,s.at,s.role,f.kind,f.scope,f.slot,
             f.valid_from,f.valid_to,f.verified_at,f.expires,f.revision"""
_JOIN = """pa_mem_facts f JOIN pa_mem_sources s ON s.account=f.account AND s.source_id=f.source_id"""
_CURRENT = """f.account=? AND f.valid_from<=? AND (f.valid_to IS NULL OR f.valid_to>?)
              AND (f.expires IS NULL OR f.expires>?)"""


def _public(row):
    result = dict(row)
    result.pop('ordinal', None)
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


def _candidates(db, account, clock, t, keys, dense, include_answers, *, history=(), events=False):
    """Screen for authority and temporal validity before a row can occupy a shortlist slot."""
    weights = Counter()
    # High-frequency terms must neither scan the ledger nor drown out rare entities.
    for key in keys:
        ids = word_vectors.postings(db, account, key)
        if include_answers:
            ids.extend(word_vectors.postings(db, account, "answer:" + key))
        weight = 1 + math.log(161 / min(161, len(ids) + 1))
        for mid in ids:
            weights[mid] += weight
    ids = list(dict.fromkeys([*dense, *(mid for mid, _ in weights.most_common(384))]))
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    points = history or (t,)
    validity = ["(f.valid_from<=? AND (f.valid_to IS NULL OR f.valid_to>?))"] * len(points)
    params = [date for date in points for _ in range(2)]
    if events:
        validity.append("(f.slot='' AND f.valid_from<=? AND f.valid_to IS NULL)")
        params.append(clock.timestamp())
    rows = db.execute(f"""SELECT {_FIELDS},f.rowid AS ordinal FROM {_JOIN}
        WHERE f.account=? AND ({" OR ".join(validity)}) AND (f.expires IS NULL OR f.expires>?)
        AND (s.role='user' OR ?) AND (s.blocked=0 OR f.revision>1)
        AND f.id IN ({marks})""",
        (account, *params, clock.timestamp(), include_answers, *ids))
    return heapq.nlargest(64, rows, key=lambda row: (
        row["id"] in dense, weights[row["id"]], row["valid_from"], row["ordinal"]))


def _attendance_candidates(db, account, clock, project):
    """Use authorised ledger rows, not the ranked top-k, for a bounded count."""
    maximum = 256
    point = clock.timestamp()
    # Intersect both postings *before* the cap. Unrelated project notes or meetings
    # on a different project must not consume the entire counting window.
    scope = """AND EXISTS (SELECT 1 FROM pa_mem_terms p
        WHERE p.account=f.account AND p.id=f.id AND p.term=?)""" if project else ""
    params = ("project:" + project,) if project else ()
    rows = db.execute(f"""SELECT {_FIELDS}, f.rowid AS ordinal FROM {_JOIN}
        JOIN pa_mem_terms terms ON terms.account=f.account AND terms.id=f.id
        WHERE {_CURRENT} AND terms.term='event:meeting' AND s.role='user' AND f.slot='' AND f.expires IS NULL
          AND (s.blocked=0 OR f.revision>1) AND julianday(s.at)<=julianday(?) {scope}
        ORDER BY f.rowid DESC LIMIT ?""",
        (account, point, point, point, clock.isoformat(), *params, maximum + 1)).fetchall()
    # On overflow, still provide ordinary evidence, but never publish a truncated number.
    return rows if len(rows) <= maximum else None


def _related(db, account, clock, t, query, asked, anchor):
    """Follow exactly one explicit project-to-owner link, and only for the requested topic."""
    owner = memory_facets.ownership(normalize(anchor["text"]))
    topics = {key for key in asked if key.startswith("topic:")} - {"topic:lead"}
    if not owner or not topics or len(owner[1]) < 2:
        return []
    token = owner[1] if owner[1].isascii() else owner[1][:2]
    result = []
    for row in _candidates(db, account, clock, t, [token], (), False):
        text = normalize(row["text"])
        if (row["id"] == anchor["id"] or owner[1] not in text or row["expires"]
                or sensitive(text) or row["slot"].startswith(("lead:", "style:", "format:"))):
            continue
        facets = memory_facets.facets(text)
        project = memory_facets.project(text)
        if project and "project:" + project not in asked:
            continue
        # A name in a list of recipients is not the subject of a preference.
        if not re.match(r"(?:我(?:的)?(?:同事|朋友|主管|同学))?" + re.escape(owner[1]), text):
            continue
        focused = asked - {"topic:lead"} - {key for key in asked if key.startswith("project:")}
        if topics & facets and memory_facets.supported(query, text, focused, facets):
            item = _public(row)
            item["via"] = anchor["source_id"]
            result.append((len(topics & facets), item))
    result.sort(key=lambda pair: -pair[0])
    return [r for _, r in result[:2]]


def _version_at(db, account, slot, point, now):
    """Use the existing account/slot/time index even for facts older than the vector window."""
    return db.execute(f"""SELECT {_FIELDS} FROM {_JOIN}
        WHERE {_CURRENT} AND f.slot=? AND s.role='user' AND (s.blocked=0 OR f.revision>1)
        ORDER BY f.valid_from DESC, f.rowid DESC LIMIT 1""",
        (account, point, point, now, slot)).fetchall()


def _price_after(db, account, item, subject, clock, exclude_cid):
    """A brief, adjacent price report can explain one explicit purchase.

    Check the source stream *before* testing eligibility. Even a deleted or
    unindexed intervening message is a barrier, not a row to skip over.
    """
    if item["cid"] == exclude_cid or item["revision"] != 1:
        return None
    following = db.execute("""SELECT s.source_id, s.blocked, s.role, s.at, f.id, f.text, f.revision
        FROM pa_mem_sources s LEFT JOIN pa_mem_facts f USING(account,source_id)
        WHERE s.account=? AND s.cid=? AND s.rowid>(
            SELECT rowid FROM pa_mem_sources WHERE account=? AND source_id=?)
        ORDER BY s.rowid LIMIT 2""", (account, item["cid"], account, item["source_id"]))
    start = stamp(item["at"])
    for sid, blocked, role, at, mid, text, revision in following:
        when = stamp(at)
        if (blocked or not mid or revision != 1 or when > clock or not 0 <= (when - start).total_seconds() <= 1800
                or forbidden(db, account, item["cid"], sid, text, as_of=clock)):
            return None
        if role == "assistant" and re.fullmatch(r"(?:好|好的|收到|了解|知道了)[。！! ]*", text):
            continue
        if role != "user" or not memory_facets.price_continuation(subject, normalize(text)):
            return None
        row = db.execute(f"""SELECT {_FIELDS} FROM {_JOIN}
            WHERE f.account=? AND f.id=? AND f.slot='' AND f.expires IS NULL""", (account, mid)).fetchone()
        if row:
            return _public(row)
        return None
    return None


def _semantic_hints(db, account, query, ranker):
    if ranker is None:
        return {}
    version = epoch(db, account)
    try:
        return ranker.search(account, version, query)
    except Exception:
        # Native inference engines also raise library-specific, non-RuntimeError exceptions.
        return {}


def _strongest(scores, minimum, margin):
    pairs = sorted(scores.items(), key=lambda pair: -pair[1])[:2]
    if not pairs or pairs[0][1] < minimum:
        return None
    if len(pairs) > 1 and pairs[0][1] - pairs[1][1] < margin:
        return None
    return pairs[0][0]


def _spread(ranked, groups=()):
    """Give comparably grounded events in other threads room before repeating a source."""
    first, repeats, seen = [], [], set()
    for pair in ranked:
        cid = pair[1]["cid"]
        if groups:
            found = memory_facets.matched_facets(normalize(pair[1]["text"]), groups)
            cid = tuple(frozenset(found & group) for group in groups)
        (repeats if cid in seen else first).append(pair)
        seen.add(cid)
    return first + repeats


def _duplicate_key(item, family, query, multiple, meeting, by_record):
    text = normalize(item["text"])
    if isinstance(family, tuple):
        # An earlier value can become valid again after an intervening change.
        return text, family
    if multiple and not family and item["role"] == "user" and (meeting or memory_facets.companion_event(query, text)):
        if meeting:
            text = memory_facets.event_dates(text)
        try:
            recorded = stamp(item["at"])
            dates = periods(text, recorded)
        except (ValueError, OverflowError):
            dates = ()
        # Do not count a repeated assertion as a new occurrence merely because
        # the user sent it twice. Only a distinct, explicit day separates them.
        if len(dates) == 1 and dates[0][1] - dates[0][0] == 86400:
            day = dates[0][0]
            if meeting and not by_record:
                item["meeting_day"] = datetime.fromtimestamp(day, recorded.tzinfo).date().isoformat()
                return memory_facets.dated_meeting_key(text), day
            return text, day
    return text


def recall(db, account, query, now, limit=6, *, ranker=None, exclude_cid=None):
    q = normalize(without_directions(query))[:1000]
    profiles = profile_terms(normalize(query)[:1000])
    if (profiles is None or not sanitize(query) or limit <= 0
            or re.fullmatch(r"(?:请问|你好[, ]*)?你(?:到底|究竟)?(?:是谁|叫什么(?:名字)?|能做什么)[呀啊吗?!。 ]*", q)):
        return []
    clock = stamp(now)
    try:
        intervals = periods(q, clock)
    except (ValueError, OverflowError):
        return []
    snapshots = tuple(min(clock.timestamp(), b - .001) if a <= clock.timestamp() else -math.inf
                      for a, b in intervals)
    tokens = terms(q)
    future = bool(snapshots and max(snapshots) == -math.inf)
    advice = set()
    if len(intervals) == 1 and intervals[0][1] > clock.timestamp() and "@meeting" not in tokens:
        advice = memory_facets.planning_topics(q)
    if future or advice:
        if "@meeting" not in tokens and not advice:
            return []
        # For planning, the requested date belongs to the proposed activity.
        # The agenda supplies actual appointments. Only current tastes can guide advice.
        snapshots = intervals = ()
    t = max(snapshots, default=clock.timestamp())
    # Product, order and document identifiers are stronger than generic topic words.
    references = {word for word in tokens if word.isascii() and len(word) >= 5
                  and re.search("[a-z]", word) and re.search("[0-9]", word)}
    asked = memory_facets.facets(q)
    groups = memory_facets.alternatives(q, asked)
    project = memory_facets.mentioned_project(q)
    roles = memory_facets.requested_roles(q)
    pairs = memory_facets.role_pairs(q, roles)
    if pairs is None:
        return []
    if pairs:
        groups = tuple(g for g in groups if not any(tag.startswith("project:") for tag in g))
        groups += ({f"project:{name}" for name, _ in pairs},)
    purchase = memory_facets.purchase_name(q) if not groups else ""
    for group in groups:
        asked.update(group)
    keys = sorted(references or tokens | asked | profiles)[:200]
    if not keys:
        return []
    include_answers = bool(re.search(
        r"你(?:说|建议|写)|你(?:之前|上次|此前|曾经?|当时|刚才)(?:给我|帮我|向我)?"
        r"(?:说|推荐|提到|建议|写|回答|介绍|列|提供|给出)|之前的回答|your answer|you recommended", q))
    comparison = len(snapshots) > 1
    multiple = comparison or bool(pairs) or len(roles) > 1 or memory_facets.multiple(q)
    by_record = bool(re.search(r"聊过|聊了|提过|提到|说过|说了|问过|发过的消息|写下|记下", q))
    meeting = memory_facets.attendance_request(q, by_record)
    if meeting:
        keys.append("event:meeting")
    events = (intervals if (by_record or multiple or re.search(
                r"出差|出行|旅行|参加|去过|去了|做了|看过|买[过了]|完成|发生|昨天|昨日|前天|今天|昨晚|"
                r"上上?(?:个)?(?:周|星期|礼拜)|(?:这|本)周|(?:过去|最近|近).{1,4}(?:天|周|个月)", q))
              and not re.search(r"月(?:份)?(?:开始|以来|起|之前|之后|前|后)", q) else ())
    required = tokens & {"@quote", "@payment", "@home"}
    # Find each explicit subject at each requested date via the timeline index.
    # A missing version cannot be substituted by a similar project or role.
    projects = sorted(tag[8:] for tag in asked if tag.startswith("project:"))
    dimensions = {tag for tag in asked if not tag.startswith("project:")}
    exact, slots = [], []
    if required == {"@home"} and not (by_record or include_answers or references) and residence_question(q):
        slots = ["home"]
    elif not (required or include_answers or references):
        if projects and roles and dimensions == {"topic:lead"}:
            targets = pairs or [(name, role) for name in projects for role in roles]
            slots = [f"lead:{name}:{role}" for name, role in targets]
        elif re.search(r"预算(?:上限|限额)", q) and not dimensions:
            if not projects and "项目" in q:
                return []
            personal_slot = "computer-budget" if re.search("换机|电脑|笔记本", q) else "budget-limit"
            slots = ["budget-limit:" + name for name in projects] or [personal_slot]
    if slots:
        exact = [row for point in snapshots or (t,) for slot in slots
                 for row in _version_at(db, account, slot, point, clock.timestamp())]
        if not exact:
            return []
    attendance = None
    if (meeting and not by_record and not groups and not future and not required and not references
            and not include_answers and not sensitive(q) and memory_facets.count_meetings(q, meeting)):
        attendance = _attendance_candidates(db, account, clock, project)
    recalled = (attendance is None and not future and not advice and not exact and not references and not required
                and not sensitive(q) and memory_facets.background_allowed(q))
    dense = word_vectors.similar(db, account, q) if recalled else {}
    sentences = _semantic_hints(db, account, q, ranker) if recalled and len(q) <= 112 else {}
    preferred = _strongest(sentences, .50, .032)
    # Close neighbors compete on a single-fact question, but may all be evidence
    # for a comparison. Apply the same eligibility, entity and detail gates below.
    best = max(sentences.values(), default=0)
    group_floor = max(.52, best - .10) if multiple else 2
    personal = memory_facets.personal_question(q)
    static_hit = _strongest(dense, .47, .10) if not sentences else None
    short = {*dense, *(mid for mid, rev in sentences)}
    candidates = attendance if attendance is not None else exact or _candidates(
        db, account, clock, t, keys, short, include_answers, history=snapshots, events=bool(events))
    ranked, companions = [], []
    followup_budget = 6
    for row in candidates:
        item = _public(row)
        slot, scope = item["slot"], item["scope"]
        text = normalize(item["text"])
        if future or advice:
            if item["role"] != "user":
                continue
            if advice:
                if (item["kind"] not in ("fact", "preference") or scope or slot or item["expires"]
                        or not memory_facets.relevant_preference(text, advice)):
                    continue
            elif item["kind"] != "preference" or scope != "会议":
                continue
        if meeting:
            text = memory_facets.event_dates(text)
            if (item["role"] != "user" or slot or item["expires"]
                    or not memory_facets.meeting_evidence(text, meeting, by_record, asked)):
                continue
        if events and (by_record or not slot) and not events_in_period(text, item["at"], events, by_record=by_record):
            continue
        if (exclude_cid and item["cid"] == exclude_cid and text in q) or sensitive(text) - sensitive(q):
            continue
        if slot.startswith(("style:", "format:")):
            project_match = profiles and scope.endswith("项目预算") and scope in q
            if ("profile:" + scope not in profiles and not project_match) or required:
                continue
            score = 6 if project_match else 2 if scope == "global" else 4
        else:
            if (purchase and not memory_facets.purchase_match(purchase, text)) or memory_facets.price_continuation("", text):
                continue
            matches = terms(text) & (advice or tokens)
            if meeting:
                # E.g. an explicitly attended review is evidence for “which meetings”.
                matches.add("@attendance")
            if slot == "home" and "@home" in tokens:
                matches.add("@home")
            if required - matches or (references and not references.intersection(matches)):
                continue
            found = memory_facets.matched_facets(text, groups)
            required_tags = memory_facets.required_facets(asked, found, groups) if groups else asked
            if required_tags is None:
                continue
            if not memory_facets.supported(q, text, required_tags, found):
                subject = memory_facets.priced_subject(q, text) if followup_budget else ""
                if not subject or slot or item["role"] != "user" or item["expires"]:
                    continue
                followup_budget -= 1
                price = _price_after(db, account, item, subject, clock, exclude_cid)
                if not price:
                    continue
                combined = text.rstrip(_ENDINGS) + "," + normalize(price["text"])
                if not memory_facets.supported(q, combined, required_tags, found):
                    continue
                item["_price"] = price
            semantic = dense.get(row["id"], 0)
            key = (row["id"], row["revision"])
            confidence = sentences.get(key, 0)
            # A paraphrase can tie with an unrelated third-person report. Require a
            # first-person source and a concrete shared cue before breaking such a tie.
            personal_match = (personal and item["role"] == "user" and confidence >= max(.52, best - .08)
                              and memory_facets.personal_match(q, text))
            related = key == preferred or row["id"] == static_hit or confidence >= group_floor or personal_match
            overlap = asked & found
            # A generic answer field is not the subject of a personal question.
            if personal and "topic:venue" in overlap:
                overlap.discard("topic:venue")
                matches -= {"地点", "地方", "位置"}
            if project and "topic:lead" in asked and not slot.startswith("lead:"):
                continue
            if "topic:lead" in asked and slot.startswith("lead:"):
                if pairs and tuple(slot.split(":")[1:]) not in pairs:
                    continue
                if roles and slot.split(":")[-1] not in roles:
                    continue
                score = 14
            else:
                if not (matches or overlap or related):
                    # An aggregate can span events described in different words.
                    # Reserve weak semantic hints for *other* threads after a
                    # direct match, without changing the winner or admitting
                    # ineligible dates, withdrawn sources or inferred amounts.
                    if (multiple and personal and not groups and not slot and not item["expires"]
                            and item["role"] == "user" and confidence >= max(.46, best - .21)
                            and memory_facets.companion_event(q, text)):
                        item["semantic_only"] = True
                        companions.append((confidence, item))
                    continue
                if not overlap and not required and not references and not related and len(matches) == 1:
                    single = next(iter(matches))
                    if single in ("@decision", "上回", "去过", "家里", "当时", "我家", "我在", "上次",
                                  "工作", "当初", "以前", "平时", "我们", "最近", "现在", "什么", "名字"):
                        continue
                score = sum(3 if w.startswith("@") or w.isascii() else 2 for w in matches)
                score += sum(5 if key.startswith(("project:", "city:", "person:")) else 4 for key in overlap)
                score += round(semantic * 3 + max(0, confidence - .38) * 16, 2)
                if related:
                    score += 2
                if personal_match:
                    score += 2
                if related and not matches and not overlap:
                    item["semantic_only"] = True
                if item["revision"] > 1:
                    score += 1
                if item["expires"]:
                    score *= .75
        ranked.append((score, item))
    ranked.sort(key=lambda pair: -pair[0])
    chosen, seen = [], set()
    named = re.search(r"给(?!我|你|他|她|谁|哪)([\u4e00-\u9fff]{2,3}?)(?:什么|哪|发|了|的|送)", q)
    if named and named[1] not in ("对方", "别人", "客户", "甲方", "公司"):
        ranked = [(s, r) for s, r in ranked if named[1] in r["text"]]
        ranked = [(s, r) for s, r in ranked if s == ranked[0][0]]
    else:
        named = None
    if ranked and project and "topic:lead" in asked and len(roles) <= 1 and not comparison and not groups:
        anchor = ranked[0][1]
        if anchor["slot"].startswith("lead:"):
            ranked = [ranked[0]] + [(1, r) for r in _related(db, account, clock, t, q, asked, anchor)]
    elif ranked:
        # Weakly related records should not displace a concise, well-grounded answer.
        # An aggregate may name several objects. A separate event often shares only
        # one of those nouns, so it need not clear the score of a compound match.
        # Explicit attendance has already passed the participant, type, project
        # and date checks. A high cosine score on a different event is not a veto.
        if not meeting or by_record:
            threshold = min(4.0, ranked[0][0] * .25) if multiple else ranked[0][0] * .47
            ranked = [(s, r) for s, r in ranked if s >= threshold or r["slot"].startswith(("style:", "format:"))]
        if multiple:
            ranked = _spread(ranked, groups)
            if companions and any(not r.get("semantic_only") and not r["slot"] for _, r in ranked):
                taken = {r["cid"] for _, r in ranked}
                extra = 0
                for pair in sorted(companions, key=lambda p: -p[0]):
                    if pair[1]["cid"] not in taken:
                        taken.add(pair[1]["cid"])
                        ranked.append(pair)
                        extra += 1
                        if extra == 2:
                            break
    verified = None
    if attendance is not None and ranked:
        # Run the same day, actor, type, project, privacy and duplicate checks as
        # the evidence preview. Only single-day assertions can support a count.
        distinct = {}
        for score, item in ranked:
            key = _duplicate_key(item, "", q, multiple, meeting, by_record)
            if (not item.get("meeting_day") or item.get("semantic_only")
                    or not memory_facets.single_meeting(item["text"])):
                break
            distinct.setdefault(key, (score, item))
        else:
            verified = len(distinct)
            ranked = list(distinct.values())
    budget = 1200
    texts = set()
    for _, item in ranked:
        slot = item["slot"]
        family = slot.partition(":")[0] if slot.startswith(("style:", "format:")) else slot
        if comparison and (family in ("home", "computer-budget", "computer-quote") or family.startswith(("lead:", "budget-limit"))):
            family = (family, item["valid_from"])
            item["periods"] = [n for n, point in enumerate(snapshots, 1)
                               if item["valid_from"] <= point and (item["valid_to"] is None or item["valid_to"] > point)]
        identity = _duplicate_key(item, family, q, multiple, meeting, by_record)
        if (family and family in seen) or identity in texts:
            continue
        price = item.pop("_price", None)
        if price:
            if (len(chosen) + 2 > min(limit, 40) or budget < len(item["text"]) + len(price["text"])
                    or any(x["id"] == price["id"] for x in chosen)):
                continue
            price["follows"] = item["source_id"]
        texts.add(identity)
        seen.add(family)
        item["ambiguous"] = bool(named and len(ranked) > 1)
        item["text"] = item["text"][:min(500, budget)]
        budget -= len(item["text"])
        chosen.append(item)
        if price:
            texts.add(normalize(price["text"]))
            budget -= len(price["text"])
            chosen.append(price)
        if len(chosen) == min(limit, 40) or budget <= 0:
            break
    if chosen and verified:
        chosen[0]["verified_attendance"] = verified
    return chosen


def _with_echoes(db, account, rows, *, disabling=False):
    """Revoke generated restatements, never another user's independent statement."""
    fragments = set()
    for row in rows:
        if disabling and row["role"] != "user":
            continue
        text = normalize(without_directions(row["text"])).strip(_ENDINGS)
        piece = re.sub(r"^(?:请记住|记住|我的|我|你的|你)+", "", text)
        if len(piece) >= (6 if disabling else 3):
            fragments.add(piece)
    if not fragments:
        return rows
    ids = {r["id"] for r in rows}
    # A whole conversation may contain thousands of facts. Avoid scanning every
    # fragment against every answer when only the first few characters can match.
    prefixes = {}
    for fragment in fragments:
        prefixes.setdefault(fragment[:3], []).append(fragment)
    echoes = db.execute(f"SELECT {_FIELDS} FROM {_JOIN} WHERE f.account=? AND s.role='assistant'", (account,))
    result = list(rows)
    for echo in echoes:
        if echo["id"] in ids:
            continue
        text = normalize(echo["text"])
        if any(text.startswith(piece, pos) for pos in range(len(text) - 2)
               for piece in prefixes.get(text[pos:pos + 3], ())):
            result.append(echo)
    return result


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
            (f.text=? OR (rtrim(f.text,?)=? AND ?<>'') OR (f.slot<>'' AND f.slot=? AND ?='forget'))""",
            (account, fact["text"], _ENDINGS, fact["text"].rstrip(_ENDINGS),
             fact["text"].rstrip(_ENDINGS), fact["slot"], action)).fetchall()
        if action == "correct":
            text = sanitize(payload.get("text")) if isinstance(payload, dict) else ""
            info = classify(text, "user") if text and len(text) <= 2000 else None
            if not info or info[3]:
                raise ValueError("纠正内容无效")
            kind, scope, slot = info[:3]
            # Validate a proposed day before recording a tombstone or changing an index.
            recorded = stamp(fact["at"])
            effective = _effective(text, recorded, slot)
            start = fact["valid_from"] if effective is recorded else effective.timestamp()
    else:
        raise ValueError("不支持的记忆操作")
    rows = _with_echoes(db, account, rows, disabling=action == "disable_source")
    for row in rows:
        mid = row["id"]
        if action != "disable_source":
            db.executemany("INSERT OR IGNORE INTO pa_mem_rules VALUES(?,'digest',?)",
                           [(account, _fingerprint(account, value))
                            for value in (row["text"], row["text"].rstrip(_ENDINGS)) if value])
            db.execute("""INSERT OR IGNORE INTO pa_mem_rules SELECT account,'digest',digest
                          FROM pa_mem_full_digest WHERE account=? AND source_id=?""", (account, row["source_id"]))
        db.execute("DELETE FROM pa_mem_full_digest WHERE account=? AND source_id=?", (account, row["source_id"]))
        db.execute("UPDATE pa_mem_sources SET blocked=1 WHERE account=? AND source_id=?",
                   (account, row["source_id"]))
        db.execute("DELETE FROM pa_mem_terms WHERE account=? AND id=?", (account, mid))
        db.execute("DELETE FROM pa_mem_vectors WHERE account=? AND id=?", (account, mid))
        if action == "correct" and mid == target_id:
            if slot != row["slot"]:
                _withdraw(db, account, row["slot"], row["valid_from"])
            db.execute("""UPDATE pa_mem_facts SET text=?,kind=?,scope=?,slot=?,verified_at=?,
                          valid_from=?,valid_to=NULL,
                          expires=NULL,revision=revision+1 WHERE account=? AND id=?""",
                       (text, kind, scope, slot, now, start, account, mid))
            _index(db, account, mid, text, slot, scope)
        else:
            if action == "forget" and row["slot"]:
                db.execute("DELETE FROM pa_mem_boundaries WHERE account=? AND slot_digest=?",
                           (account, _fingerprint(account, row["slot"])))
            elif action != "forget":
                _withdraw(db, account, row["slot"], row["valid_from"])
            db.execute("DELETE FROM pa_mem_facts WHERE account=? AND id=?", (account, mid))
    if action == "correct":
        _timeline(db, account, slot)
    _bump(db, account)
    return {"action": action, "id": target_id, "privacy_epoch": epoch(db, account),
            "source_ids": [r["source_id"] for r in rows], "retained_chat": True}
