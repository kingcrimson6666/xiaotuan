"""Qualify answers for reuse independently of delivery and transcript visibility.

Only a user row in this account and turn can establish an answer's origin.
Never infer parentage from neighboring rows, matching words or timestamps.
"""
import json
import re

from . import memory


SCHEMA = """
CREATE TABLE IF NOT EXISTS pa_answer_origin(
 account TEXT NOT NULL, answer TEXT NOT NULL, cid TEXT NOT NULL, submission TEXT,
 origin TEXT, revoked INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(account,answer));
CREATE INDEX IF NOT EXISTS pa_answer_turn ON pa_answer_origin(account,cid,submission);
CREATE INDEX IF NOT EXISTS pa_answer_parent ON pa_answer_origin(account,origin);
CREATE TABLE IF NOT EXISTS pa_private_turn(
 account TEXT NOT NULL,cid TEXT NOT NULL,submission TEXT NOT NULL,PRIMARY KEY(account,cid,submission));
CREATE INDEX IF NOT EXISTS pa_masked_source ON pa_mem_sources(account,cid) WHERE blocked=1;
"""


def restrict(db, account, sid):
    """Persist a restriction without copying any text into the memory database."""
    db.execute("""INSERT INTO pa_mem_sources(account,source_id,cid,role,at,blocked)
        SELECT account,id,conversation_id,role,created_at,1 FROM records WHERE account=? AND id=?
        ON CONFLICT(account,source_id) DO UPDATE SET blocked=1""", (account, sid))


def routing_filters(db, account):
    disabled = {r[0] for r in db.execute("SELECT key FROM pa_mem_rules WHERE account=? AND kind='cid'",
                                        (account,))}
    # Titles can be generated from raw text. Hide them if their source is uncertain.
    masked = {r[0] for r in db.execute("""SELECT cid FROM pa_mem_sources WHERE account=? AND blocked=1
        UNION SELECT s.cid FROM pa_mem_facts f JOIN pa_mem_sources s USING(account,source_id)
              WHERE f.account=? AND f.valid_to IS NOT NULL
        UNION SELECT cid FROM pa_answer_origin WHERE account=? AND origin IS NULL""",
        (account, account, account))}
    return disabled, masked


def safe_title(cid, title, masked):
    if cid in masked or not memory.sanitize(title) or memory.private(title):
        return ""
    return title


def private_turn(db, account, cid, submission):
    return db.execute("SELECT 1 FROM pa_private_turn WHERE account=? AND cid=? AND submission=?",
                      (account,cid,submission)).fetchone() is not None


def quarantine_legacy(db, account):
    """Apply opt-outs before either routing or the asynchronous backfill can see old data."""
    unknown = {r[0] for r in db.execute("""SELECT r.id FROM records r
        WHERE r.account=? AND r.kind='history' AND r.role='assistant' AND r.evidence=1
        AND NOT EXISTS (SELECT 1 FROM pa_answer_origin a WHERE a.account=r.account AND a.answer=r.id)""",
        (account,))}
    # Older versions could skip a private input without recording the restriction, or
    # index the second part of a split request after losing the original opt-out.
    inputs = db.execute("""SELECT r.id,r.text,r.conversation_id,s.source_id,
            CASE WHEN r.dispatch_id IS NOT NULL THEN q.text END AS original
        FROM records r JOIN requests q ON q.account=r.account AND q.id=r.request_id
        LEFT JOIN pa_mem_sources s ON s.account=r.account AND s.source_id=r.id
        WHERE r.account=? AND r.role='user' AND r.evidence=1 AND r.kind IN ('message','history')
        AND (s.source_id IS NULL OR (s.blocked=0 AND r.dispatch_id IS NOT NULL AND q.text<>r.text))""",
        (account,))
    affected = set(unknown)
    for row in inputs:
        original = row["original"]
        if original and (memory.private(original) or not memory.sanitize(original)):
            affected.add(row["id"])
        elif row["source_id"] is None and memory.forbidden(
                db, account, row["conversation_id"], row["id"], row["text"]):
            affected.add(row["id"])
    for sid in affected:
        if db.execute("SELECT 1 FROM pa_mem_sources WHERE account=? AND source_id=?", (account, sid)).fetchone():
            memory.invalidate(db, account, sid)
        else:
            restrict(db, account, sid)
    return affected


def revoke(db, account, sources):
    """Return all affected IDs. A later replay must never re-authorize an answer."""
    affected = set(sources)
    if not affected:
        return affected
    ids = json.dumps(list(affected))
    children = {r[0] for r in db.execute("""SELECT answer FROM pa_answer_origin
        WHERE account=? AND origin IN (SELECT value FROM json_each(?)) AND revoked=0""", (account, ids))}
    for answer in children - affected:
        memory.invalidate(db, account, answer)
    affected.update(children)
    ids = json.dumps(list(affected))
    db.execute("""UPDATE pa_answer_origin SET revoked=1 WHERE account=?
                  AND answer IN (SELECT value FROM json_each(?))""", (account, ids))
    db.execute("""UPDATE records SET evidence=0 WHERE account=? AND role='assistant'
                  AND id IN (SELECT value FROM json_each(?))""", (account, ids))
    db.execute("""DELETE FROM pa_input WHERE account=? AND source IN (SELECT value FROM json_each(?))
                  AND trusted=0""", (account, ids))
    db.execute("""DELETE FROM pa_briefs WHERE account=? AND EXISTS (
        SELECT 1 FROM json_each(body,'$.sources') WHERE value IN (SELECT value FROM json_each(?)))""",
        (account, ids))
    for row in db.execute("""SELECT id,result_id FROM dispatches d WHERE account=? AND action='summary'
            AND EXISTS (SELECT 1 FROM json_each(d.sources) WHERE value IN (SELECT value FROM json_each(?)))""",
            (account, ids)).fetchall():
        db.execute("""UPDATE records SET text='关联资料已移除，请重新生成回顾。'
                      WHERE account=? AND id=? AND kind='summary'""", (account, row["result_id"]))
        db.execute("""UPDATE dispatches SET sources='[]',version=version+1
                      WHERE account=? AND id=?""", (account, row["id"]))
    return affected


def _activate(assistant, db, account, answer, origin):
    parent = db.execute("""SELECT id,conversation_id,text FROM records WHERE account=?
                          AND id=? AND role='user'""", (account, origin)).fetchone()
    child = db.execute("""SELECT id,conversation_id,text FROM records WHERE account=?
                         AND id=? AND role='assistant'""", (account, answer)).fetchone()
    if not parent or not child:
        return
    if not db.execute("""UPDATE pa_answer_origin SET origin=? WHERE account=? AND answer=?
                         AND revoked=0 AND (origin IS NULL OR origin=?)""",
                      (origin, account, answer, origin)).rowcount:
        return
    if any(memory.forbidden(db, account, row["conversation_id"], row["id"], row["text"])
           for row in (parent, child)):
        return
    text = child["text"].strip("。！!. ")
    if (re.fullmatch(r"好的?|收到|已收到|明白了?|谢谢",text)
            or re.sub(r"^(?:已收到|收到)[:：]\s*", "", text) == parent["text"].strip("。！!. ")):
        return
    db.execute("UPDATE records SET evidence=1 WHERE account=? AND id=?", (account, answer))
    assistant.enqueue(db, account, answer)


def product(assistant, db, account, cid, answer, dispatch):
    """All attempts of a redirected dispatch share its original instruction."""
    db.execute("UPDATE records SET evidence=0 WHERE account=? AND id=?", (account, answer))
    row = db.execute("""SELECT id FROM records WHERE account=? AND dispatch_id=? AND role='user'
                        ORDER BY rowid LIMIT 1""", (account, dispatch)).fetchone()
    if row:
        db.execute("INSERT OR IGNORE INTO pa_answer_origin(account,answer,cid) VALUES(?,?,?)",
                   (account, answer, cid))
        _activate(assistant, db, account, answer, row[0])


def native(assistant, db, account, cid, submission, answer=None):
    if answer:
        db.execute("""INSERT INTO pa_answer_origin(account,answer,cid,submission) VALUES(?,?,?,?)
            ON CONFLICT(account,answer) DO UPDATE SET submission=excluded.submission
            WHERE pa_answer_origin.submission IS NULL""", (account, answer, cid, submission or None))
    if not submission:
        return
    turn = (account, cid, submission)
    if private_turn(db, account, cid, submission):
        return
    parents = db.execute("""SELECT sid FROM pa_imported WHERE account=? AND cid=? AND submission=?
                          UNION SELECT sid FROM pa_native WHERE account=? AND cid=? AND submission=?""",
                         turn + turn).fetchall()
    if len(parents) != 1:
        return
    for row in db.execute("""SELECT answer FROM pa_answer_origin WHERE account=? AND cid=? AND submission=?
                             AND revoked=0""", turn).fetchall():
        _activate(assistant, db, account, row[0], parents[0][0])
