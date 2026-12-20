"""SQLite projection of immutable final replies and per-conversation read positions."""
from datetime import datetime, timezone
import re

# A transcript can first become accessible after another client already saw a live
# reply. Its pre-cutover rows must sort below every live read receipt, even then.
# Both ranges are exactly representable by JavaScript Number.
LIVE_START = 1 << 40

SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox_cutover(id INTEGER PRIMARY KEY CHECK(id=1), at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS inbox_results(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, conversation_id TEXT NOT NULL,
 record_id TEXT NOT NULL, returned_at TEXT NOT NULL,
 UNIQUE(account,record_id), FOREIGN KEY(account,record_id) REFERENCES records(account,id) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS inbox_latest ON inbox_results(account,conversation_id,returned_at DESC,seq DESC);
CREATE INDEX IF NOT EXISTS inbox_watermark ON inbox_results(account,conversation_id,seq DESC);
CREATE TABLE IF NOT EXISTS inbox_reads(
 account TEXT NOT NULL,conversation_id TEXT NOT NULL,seq INTEGER NOT NULL,
 PRIMARY KEY(account,conversation_id),FOREIGN KEY(account,conversation_id) REFERENCES conversations(account,id));
CREATE TABLE IF NOT EXISTS inbox_pins(
 account TEXT NOT NULL, conversation_id TEXT NOT NULL, position INTEGER NOT NULL,
 PRIMARY KEY(account,conversation_id), FOREIGN KEY(account,conversation_id) REFERENCES conversations(account,id));
CREATE TABLE IF NOT EXISTS inbox_pin_settings(account TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS inbox_native_unavailable(
 account TEXT NOT NULL,conversation_id TEXT NOT NULL,PRIMARY KEY(account,conversation_id));
CREATE TABLE IF NOT EXISTS inbox_native_links(
 account TEXT NOT NULL, conversation_id TEXT NOT NULL, submission_id TEXT NOT NULL, raw_id TEXT NOT NULL,
 PRIMARY KEY(account,conversation_id,submission_id), UNIQUE(account,conversation_id,raw_id));
CREATE INDEX IF NOT EXISTS history_source ON history_rows(account,source_id);
CREATE INDEX IF NOT EXISTS inbox_attention ON dispatches(account,target_id,status);
CREATE INDEX IF NOT EXISTS inbox_request_entry ON requests(account,entry_id,created_at);
"""


def initialize(db, at):
    if db.execute("SELECT 1 FROM inbox_cutover").fetchone():
        return
    db.execute("INSERT INTO inbox_cutover VALUES(1,?)",(at,))
    db.execute("ALTER TABLE conversations ADD COLUMN created_at TEXT")
    # The original creation event predates edits and queued inputs. Imported
    # conversations sometimes have native records older than this first event.
    db.execute("""UPDATE conversations SET created_at=coalesce((
        SELECT min(at) FROM (
          SELECT min(e.created_at) at FROM events e WHERE e.account=conversations.account
            AND e.conversation_id=conversations.id AND e.kind='conversation'
          UNION ALL SELECT min(r.created_at) FROM records r WHERE r.account=conversations.account
            AND r.conversation_id=conversations.id)),updated_at)""")
    db.execute("""INSERT INTO inbox_results(account,conversation_id,record_id,returned_at)
        SELECT r.account,r.conversation_id,r.id,r.created_at FROM records r JOIN conversations c
        ON (c.account,c.id)=(r.account,r.conversation_id)
        WHERE c.kind='child' AND r.role='assistant' AND length(trim(r.text))>0
        AND (r.kind='history' OR EXISTS (SELECT 1 FROM attempts a WHERE
            a.account=r.account AND a.result_id=r.id AND a.status='completed'))
        ORDER BY r.created_at,r.rowid""")
    db.execute("""INSERT INTO inbox_reads SELECT account,conversation_id,max(seq)
                 FROM inbox_results GROUP BY account,conversation_id""")
    # AUTOINCREMENT reserves future seq values even if an obsolete native row is
    # removed by a transcript reset. Small explicit values remain for cold imports.
    db.execute("DELETE FROM sqlite_sequence WHERE name='inbox_results'")
    db.execute("INSERT INTO sqlite_sequence(name,seq) VALUES('inbox_results',?)",(LIVE_START,))


def register(db, account, cid, sid, at, *, native=False):
    at = datetime.fromisoformat(at.replace("Z","+00:00")).astimezone(timezone.utc).isoformat()
    if db.execute("SELECT kind FROM conversations WHERE account=? AND id=?",(account,cid)).fetchone()[0] != "child":
        return
    cold = native and at < db.execute("SELECT at FROM inbox_cutover").fetchone()[0]
    seq = (db.execute("SELECT coalesce(max(seq),0)+1 FROM inbox_results WHERE seq<?",(LIVE_START,)).fetchone()[0]
           if cold else None)
    inserted = db.execute("""INSERT OR IGNORE INTO inbox_results(seq,account,conversation_id,record_id,returned_at)
                          VALUES(?,?,?,?,?)""",(seq,account,cid,sid,at))
    if cold and inserted.rowcount:
        advance(db,account,cid,seq)


def advance(db,account,cid,seq):
    return db.execute("""INSERT INTO inbox_reads VALUES(?,?,?)
          ON CONFLICT(account,conversation_id) DO UPDATE SET seq=excluded.seq WHERE excluded.seq>inbox_reads.seq""",
          (account,cid,seq)).rowcount


def readable_history(row):
    return (isinstance(row.get("text"),str) and bool(row["text"].strip())
            and not any(row.get(key) for key in ("truncated","partial","streaming","tool_calls","labels","interrupted","error_surface"))
            and not (isinstance(row.get("display_metadata"),dict) and row["display_metadata"].get("error"))
            and row.get("row_kind","message") == "message"
            and row.get("display_kind") not in ("hidden","internal_notification","error","turn_error","interrupted")
            and row.get("kind") not in ("handoff","summary","mirror","delta","progress")
            and row.get("status") not in ("running","queued","streaming","partial","error","failed","cancelled",
                                          "canceled","interrupted","aborted"))


_COLUMNS = """
SELECT c.*,s.purpose,p.position pin_position,coalesce(r.seq,0) latest_result_seq,
       coalesce(v.seq,0) read_seq, r.returned_at last_reply_at,r.record_id result_record_id,
       EXISTS(SELECT 1 FROM dispatches d WHERE d.account=c.account AND d.target_id=c.id
         AND d.status IN ('queued','running','failed','clarify','unknown','confirm_redirect')) needs_attention
"""
_JOINS = """FROM conversations c
LEFT JOIN inbox_results r ON r.seq=(SELECT i.seq FROM inbox_results i
 WHERE i.account=c.account AND i.conversation_id=c.id ORDER BY i.returned_at DESC,i.seq DESC LIMIT 1)
LEFT JOIN inbox_reads v ON (v.account,v.conversation_id)=(c.account,c.id)
LEFT JOIN inbox_pins p ON (p.account,p.conversation_id)=(c.account,c.id)
LEFT JOIN special_sessions s ON (s.account,s.conversation_id)=(c.account,c.id)
"""
_VISIBLE = """WHERE c.account=? AND NOT EXISTS(SELECT 1 FROM inbox_native_unavailable u
 WHERE (u.account,u.conversation_id)=(c.account,c.id))
"""
SELECT = _COLUMNS + _JOINS + _VISIBLE
ORDER = """ ORDER BY (c.kind='main') DESC,coalesce(r.returned_at,c.created_at) DESC,
             coalesce(r.seq,0) DESC,c.rowid DESC"""
_TEXT_MATCH = """ AND (instr(lower(c.title),lower(?))>0 OR EXISTS
             (SELECT 1 FROM records m WHERE m.account=c.account AND m.conversation_id=c.id
              AND m.role IN ('user','assistant') AND instr(lower(m.text),lower(?))>0))"""


def search_page(db, account, query, offset, limit):
    """Count and page one snapshot, without scanning matching messages twice."""
    where = _VISIBLE + " AND c.kind='child'"
    args = (account,)
    if query:
        where += _TEXT_MATCH
        args += (query, query)
        # Count only row IDs in the window. Keep conversation text and result
        # metadata outside the window's temporary table.
        sql = ("WITH hits AS (SELECT c.rowid AS rid, count(*) OVER () AS n "
               "FROM conversations c " + where + ") "
               + _COLUMNS + ", hits.n AS search_total " + _JOINS
               + " JOIN hits ON hits.rid=c.rowid ")
    else:
        # Empty query lists titles and archive entries without touching records.
        sql = _COLUMNS + _JOINS + where
    rows = db.execute(sql + ORDER + " LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
    if query and rows:
        total = rows[0]["search_total"]
    elif query and not offset:
        total = 0
    else:
        # A page past the end has no row carrying the window count.
        total = db.execute("SELECT count(*) FROM conversations c " + where, args).fetchone()[0]
    return {"conversations": [public(row) for row in rows], "total": total,
            "limit": limit, "offset": offset}


def public(row):
    item = dict(row)
    item.pop("account")
    item.pop("search_total", None)
    item["archived"] = bool(item["archived"])
    item["needs_attention"] = bool(item["needs_attention"])
    item["unread"] = item["latest_result_seq"] > item["read_seq"]
    return item


def selection(conversations):
    main = [c["id"] for c in conversations if c["kind"]=="main"]
    active = [c for c in conversations if c["kind"]=="child" and not c["archived"]]
    pins = sorted((c for c in active if c["pin_position"] is not None),key=lambda c:c["pin_position"])
    pinned_ids = [c["id"] for c in pins]
    visible = {c["id"] for c in active[:15]}
    ordinary = [c["id"] for c in active if c["pin_position"] is None and
                (c["id"] in visible or c["unread"] or c["needs_attention"])]
    return main+pinned_ids+ordinary,pinned_ids

_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+", re.MULTILINE)


def result_preview(dispatch):
    """Keep the main inbox compact without changing the source or Markdown in the child."""
    text = dispatch["result"]
    if dispatch.get("topics") is not None:
        summary = " ".join(f'{t["title"]} · {t["outcome"]}' for t in dispatch["topics"])
        text = summary or next((line for line in text.splitlines()
                                if line.startswith("未覆盖或未能核实的记录：")),
                               "这段时间没有可归纳的工作事项。")
    return " ".join(_HEADING.sub("", text).split())[:180]
