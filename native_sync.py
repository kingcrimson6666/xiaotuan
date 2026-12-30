"""Project the account's native Desktop catalogue into its conversation ledger.

Only the gateway writes Hermes state. Its private local-session receipt names the
logical routing owner and the current stored segment separately after compression.
"""
import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def inventory(home):
    path = Path(home).resolve() / "state.db"
    if not path.is_file():
        return None
    principal = "uid:" + str(os.getuid() if hasattr(os, "getuid") else path.stat().st_uid)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        # A summary carrier can contain previous turns, including opt-outs. Its
        # entire model payload is unsuitable for a directory title or preview.
        recent = "substr(m.content,1,180)"
        if any(r[1] == "_compressed_summary" for r in db.execute("PRAGMA table_info(messages)")):
            recent = "CASE WHEN m._compressed_summary=1 THEN NULL ELSE substr(m.content,1,180) END"
        # The Desktop selects a stored row. A compressed session continues to
        # route prompts through the original logical id in the creation receipt.
        return [dict(r) for r in db.execute(f"""
            WITH local AS (
              SELECT json_extract(value,'$.session_id') logical,
                     json_extract(value,'$.entry.session_id') stored
              FROM state_meta WHERE key GLOB 'gateway.local_policy.v1:*'
                AND json_extract(value,'$.principal_id')=? AND json_extract(value,'$.profile_id')=?
            ), roots AS (
              SELECT l.logical,l.stored,s.created_source surface,s.hidden root_hidden,s.archived root_archived
              FROM local l JOIN sessions s ON s.id=l.logical
              UNION ALL
              SELECT s.id,s.id,s.source,s.hidden,s.archived FROM sessions s
              WHERE s.source IN ('desktop','gui') AND s.parent_session_id IS NULL
                AND (s.user_id IS NULL OR s.user_id='' OR s.user_id=?)
                AND NOT EXISTS (SELECT 1 FROM local l WHERE s.id IN (l.logical,l.stored))
            )
            SELECT r.logical,s.id stored,r.surface,s.title,s.runtime_revision revision,s.started_at,
                   (SELECT max(id) FROM messages WHERE session_id=s.id AND active=1) last_row,
                   (s.archived OR r.root_archived) archived,(s.hidden OR r.root_hidden) hidden,
                   max(coalesce(s.last_activity_at,s.started_at,0),coalesce(m.timestamp,0)) activity,
                   {recent} recent
            FROM roots r JOIN sessions s ON s.id=r.stored LEFT JOIN messages m ON m.id=(
                SELECT id FROM messages WHERE session_id=s.id AND role='user' AND active=1 ORDER BY id DESC LIMIT 1)
            """, (principal, str(path.parent), principal))]


def compaction_links(home, logical, row_ids):
    """Resolve re-keyed messages only inside this principal's current native segment.

    Transcript rows carry display IDs, not the durable message UID. Keep the UID,
    content and native DB inside the runtime. Text equality alone is never proof.
    """
    if (not isinstance(logical, str) or not logical or len(logical) > 512
            or not isinstance(row_ids, list) or not 1 <= len(row_ids) <= 100
            or not all(type(n) is int and 0 < n < 2**63 for n in row_ids)):
        raise PermissionError()
    path = Path(home).resolve() / "state.db"
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        columns = {r[1] for r in db.execute("PRAGMA table_info(messages)")}
        if not {"message_uid", "compacted"} <= columns:
            return {}
        # Hermes may put a model-only summary in front of the first retained
        # user turn. Its _fold_summary_carrier preserves the original display
        # identity/order and UID. Never parse or project that internal prefix.
        same_content = "o.content=n.content"
        if {"_compressed_summary", "display_identity", "display_order"} <= columns:
            same_content += """ OR (n.role='user' AND (n._compressed_summary=1 OR o._compressed_summary=1)
                AND typeof(n.display_identity)='blob' AND length(n.display_identity)=32
                AND o.display_identity=n.display_identity AND o.display_order=n.display_order)"""
        # The common path (a new turn) needs just a PK and a UID index lookup.
        db.execute("BEGIN")
        pairs = db.execute(f"""
            SELECT n.session_id,n.id,n.role,o.id
            FROM messages n JOIN messages o ON o.session_id=n.session_id AND o.message_uid=n.message_uid
            WHERE n.id IN (SELECT value FROM json_each(?)) AND (n.active=1 OR n.compacted=1)
              AND n.role IN ('user','assistant') AND n.message_uid<>''
              AND o.id<n.id AND o.active=0 AND o.compacted=1
              AND o.role=n.role AND ({same_content}) AND o.timestamp=n.timestamp
              AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.session_id=n.session_id
                AND m.message_uid=n.message_uid AND (m.id>n.id OR (m.active=1 AND m.id<>n.id)))
            ORDER BY o.id""", (json.dumps(row_ids),)).fetchall()
        if not pairs:
            return {}
        stored = {r["stored"] for r in inventory(home) or []
                  if r["logical"] == logical and not r["hidden"]}
        if len(stored) != 1:
            return {}
        links, owners = {}, {}
        for segment, new, role, old in pairs:
            if segment in stored:
                link = links.setdefault(str(new), {"role": role, "previous": []})
                link["previous"].append(str(old))
                owners[old, role] = link
        if owners and db.execute("SELECT 1 FROM sqlite_master WHERE name='session_admissions'").fetchone():
            for request, user, answer in db.execute("""
                    SELECT a.request_id,json_extract(s.value,'$.result.persisted_turn.user_row_id'),
                           json_extract(s.value,'$.result.persisted_turn.final_assistant_row_id')
                    FROM session_admissions a JOIN state_meta s
                      ON s.key='gateway.admission.result.v1.'||a.admission_id
                    WHERE a.target_session_id=? AND a.status='terminal' AND a.outcome='completed'""", (logical,)):
                for ref in ((user, "user"), (answer, "assistant")):
                    link = owners.get(ref)
                    if link and request and link.setdefault("submission_id", request) != request:
                        raise ValueError("Conflicting receipts for a compacted message")
        return links


def bound_conversation(db, account, session_id, *, desktop=False):
    """The desktop addresses the current segment. Hermes can also use its logical root."""
    if not isinstance(session_id, str) or not session_id:
        return None
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_segments'").fetchone():
        # A standalone pre-migration recall database knows logical roots only.
        rows = db.execute("SELECT conversation_id FROM hermes_bindings WHERE account=? AND logical_id=?",
                          (account, session_id)).fetchall()
    else:
        rows = db.execute("""SELECT b.conversation_id FROM hermes_bindings b
            LEFT JOIN native_segments s ON (s.account,s.conversation_id,s.logical_id)
              =(b.account,b.conversation_id,b.logical_id)
            WHERE b.account=? AND (coalesce(s.stored_id,b.logical_id)=? OR (? AND b.logical_id=?))
            AND NOT EXISTS (SELECT 1 FROM inbox_native_unavailable u
              WHERE (u.account,u.conversation_id)=(b.account,b.conversation_id)) LIMIT 2""",
            (account, session_id, not desktop, session_id)).fetchall()
    return rows[0][0] if len(rows) == 1 else None


class NativeDirectory:
    def __init__(self, backend):
        self.backend = backend
        self.locks = {account: threading.RLock() for account in backend.accounts}

    @staticmethod
    def _unchanged(db, account, rows):
        """Check the current gateway inventory against one committed snapshot.

        Never cache a binding across reads. A missing or hidden session, compression,
        a title change or a pending product edit must take the reconciliation path.
        """
        known = {r["logical_id"]:r for r in db.execute("""
            SELECT b.logical_id,b.conversation_id,s.stored_id,c.title,c.archived,c.updated_at,c.summary,
                p.product_title,p.product_archived,p.native_title,p.native_archived,
                h.conversation_id IS NOT NULL AS cursor_exists, u.conversation_id IS NOT NULL AS offline
            FROM hermes_bindings b
            JOIN conversations c ON c.account=b.account AND c.id=b.conversation_id
            LEFT JOIN native_segments s USING(account,conversation_id,logical_id)
            LEFT JOIN native_projection p USING(account,conversation_id)
            LEFT JOIN history_cursors h USING(account,conversation_id)
            LEFT JOIN inbox_native_unavailable u USING(account,conversation_id)
            WHERE b.account=?""", (account,))}
        result = {}
        for row in rows:
            if row["hidden"]:
                continue
            prev = known.pop(row["logical"], None)
            if not prev:
                if row["surface"] in ("desktop","gui"):
                    return None
                continue
            if prev["offline"] or not prev["cursor_exists"] or prev["stored_id"]!=row["stored"]:
                return None
            current = (prev["title"], prev["archived"], row["title"] or "", bool(row["archived"]))
            if current != (prev["product_title"],prev["product_archived"],prev["native_title"],prev["native_archived"]):
                return None
            stamp = datetime.fromtimestamp(row["activity"],timezone.utc).isoformat() if row["activity"] else prev["updated_at"]
            if stamp > prev["updated_at"] or (stamp == prev["updated_at"] and row["recent"]
                                              and row["recent"] != prev["summary"]):
                return None
            result[prev["conversation_id"]] = row["stored"]
        if any(not v["offline"] and (v["stored_id"] or v["product_title"]) for v in known.values()):
            return None
        return result

    def refresh(self, store, account, rows=None):
        with self.locks[account]:
            if rows is None:
                rows = self.backend.native_inventory(account)
            if rows is None:
                return {}
            with store.tx() as db:
                existing = self._unchanged(db,account,rows)
                if existing is not None:
                    return existing
            changes, bindings = [], {}
            with store.tx(True) as db:
                for row in rows:
                    if row["hidden"]:
                        continue
                    logical = row["logical"]
                    bound = db.execute("SELECT conversation_id FROM hermes_bindings WHERE account=? AND logical_id=?",
                                       (account, logical)).fetchone()
                    if not bound and row["surface"] not in ("gui", "desktop"):
                        continue
                    recent = row["recent"] or ""
                    default_title = (row["title"] or recent or "新会话")[:100]
                    if not bound:
                        created = datetime.fromtimestamp(row["started_at"],timezone.utc).isoformat() if row["started_at"] else None
                        conv = store.new_conv(db, account, default_title, store.main(db, account),created)
                        self.backend._save_binding(db, account, conv["id"], logical)
                    else:
                        conv = store.conv(db, account, bound[0])
                    cid = conv["id"]
                    bindings[cid] = row["stored"]
                    db.execute("""INSERT INTO native_segments VALUES(?,?,?,?)
                        ON CONFLICT(account,conversation_id) DO UPDATE SET
                            logical_id=excluded.logical_id, stored_id=excluded.stored_id
                        WHERE logical_id<>excluded.logical_id OR stored_id<>excluded.stored_id""",
                        (account, cid, logical, row["stored"]))
                    if db.execute("DELETE FROM inbox_native_unavailable WHERE account=? AND conversation_id=?",
                                  (account,cid)).rowcount:
                        store.event(db,account,"conversation",conversation_id=cid)
                    db.execute("INSERT OR IGNORE INTO history_cursors(account,conversation_id) VALUES(?,?)",
                               (account, cid))
                    last = db.execute("SELECT * FROM native_projection WHERE account=? AND conversation_id=?",
                                      (account,cid)).fetchone()
                    # A product edit, including the initial title of a routed child,
                    # stays pending until its fenced gateway write is observed.
                    title, archived = conv["title"], conv["archived"]
                    own_title = (bool(bound) if last is None else title != last["product_title"])
                    own_archive = (bool(bound) if last is None else archived != bool(last["product_archived"]))
                    if not own_title and (last is None or (row["title"] or "") != last["native_title"]):
                        title = default_title
                    if not own_archive and (last is None or bool(row["archived"]) != bool(last["native_archived"])):
                        archived = bool(row["archived"]) and conv["kind"] != "main"
                    native_title = row["title"] or ""
                    metadata = {}
                    if own_title:
                        wanted = " ".join(title.split())[:100]
                        occupied = {r["title"] for r in rows if r["logical"] != logical}
                        if wanted in occupied:
                            wanted = wanted[:88] + " · " + cid[:8]
                        if wanted != native_title:
                            metadata["rename"] = {"title": wanted}
                    if own_archive and archived != bool(row["archived"]):
                        metadata["archive"] = {"archived": archived}
                    at = datetime.fromtimestamp(row["activity"],timezone.utc).isoformat() if row["activity"] else conv["updated_at"]
                    summary = recent if recent and (not bound or at >= conv["updated_at"]) else conv["summary"]
                    updated = max(at,conv["updated_at"]) if bound else at
                    if (title,archived,summary,updated) != (conv["title"],conv["archived"],conv["summary"],conv["updated_at"]):
                        db.execute("""UPDATE conversations SET title=?,archived=?,summary=?,updated_at=?,version=version+1
                                   WHERE account=? AND id=?""",
                                   (title,archived,summary,updated,account,cid))
                        store.event(db,account,"conversation",conversation_id=cid)
                    if metadata:
                        changes.append((cid,row,title,archived,metadata))
                    elif (last is None or (title,archived,native_title,bool(row["archived"])) !=
                          (last["product_title"],bool(last["product_archived"]),last["native_title"],bool(last["native_archived"]))):
                        self.remember(db,account,cid,title,archived,native_title,row["archived"])
                # A deleted or newly hidden session must disappear from the router.
                # Keep its existing ledger evidence and never recreate its gateway id.
                known = list(db.execute("""SELECT n.conversation_id FROM native_projection n JOIN conversations c
                              ON (c.account,c.id)=(n.account,n.conversation_id) WHERE n.account=?
                              AND c.kind='child' UNION SELECT conversation_id FROM native_segments
                              WHERE account=?""",(account, account)))
                for previous in known:
                    cid = previous["conversation_id"]
                    if cid not in bindings and db.execute("INSERT OR IGNORE INTO inbox_native_unavailable VALUES(?,?)",
                                                         (account,cid)).rowcount:
                        store.event(db,account,"conversation",conversation_id=cid)
            if changes:
                asyncio.run(self.publish(store,account,changes))
            return bindings

    @staticmethod
    def remember(db,account,cid,title,archived,native_title,native_archived):
        db.execute("INSERT OR REPLACE INTO native_projection VALUES(?,?,?,?,?,?)",
                   (account,cid,title,archived,native_title,native_archived))

    async def publish(self,store,account,changes):
        async with self.backend._connect(account) as rpc:
            for cid,row,title,archived,metadata in changes:
                revision = row["revision"]
                try:
                    for op,payload in metadata.items():
                        key = f"{cid}/{row['stored']}/{revision}/{op}/{payload}"
                        request = "pa-meta-" + hashlib.sha256(key.encode()).hexdigest()
                        reply = await rpc.call("session.mutate", session_id=row["stored"],request_id=request,
                                               expected_revision=revision,operation=op,payload=payload)
                        revision = reply["revision"]
                except self.backend.refused:
                    # Another Desktop may have revised this exact row since the
                    # read. Re-read its revision on the next refresh.
                    logging.getLogger(__name__).warning("Gateway metadata refresh deferred for %s", cid)
                    continue
                with store.tx(True) as db:
                    self.remember(db,account,cid,title,archived,
                                  metadata.get("rename",{}).get("title",row["title"] or ""),
                                  metadata.get("archive",{}).get("archived",row["archived"]))


def settled_rows(home, owners, seen):
    """Return committed replies and closed failure codes for authorized sessions only."""
    from security.model_failure import INTERRUPTED, receipt_code
    path=Path(home).resolve() / "state.db"
    final=[]
    failures=[]
    pending = {}
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='session_admissions'").fetchone():
            return final
        can_remap = {"message_uid", "compacted"} <= {r[1] for r in db.execute("PRAGMA table_info(messages)")}
        admissions=db.execute("""SELECT admission_id,target_session_id,request_id,outcome FROM session_admissions
                              WHERE status='terminal'
                              AND outcome IN ('completed','failed','interrupted','cancelled','canceled','aborted')
                              ORDER BY seq""")
        for aid,logical,submission,outcome in admissions:
            if logical not in owners or aid in seen:
                continue
            if outcome in ("interrupted","cancelled","canceled","aborted"):
                # An orphaned gateway turn can close without a final frame. Only
                # a durable terminal admission can unblock the matching FIFO.
                # Never infer this from elapsed time, error text or a disconnect.
                # If another durable record claims success, keep the barrier:
                # a conflicting receipt is not proof that execution stopped.
                conflict=db.execute("""SELECT CASE
                    WHEN length(CAST(value AS BLOB))>4194304 OR NOT json_valid(value) THEN 1
                    WHEN json_extract(value,'$.result.persisted_turn.final_assistant_row_id') IS NOT NULL
                      OR json_extract(value,'$.result.completed')=1
                      OR json_extract(value,'$.result.status') IN ('completed','success') THEN 1
                    ELSE 0 END FROM state_meta WHERE key=?""",
                    ("gateway.admission.result.v1."+aid,)).fetchone()
                if conflict and conflict[0]:
                    continue
                failures.append((owners[logical],aid,dict(submission_id=submission,
                    failure_code=INTERRUPTED)))
                continue
            if outcome == "failed":
                # No transcript row exists for many failed turns. Consult only the
                # gateway's terminal record. Never forward the upstream message.
                result=db.execute("""SELECT CASE WHEN length(CAST(value AS BLOB))<=4194304
                    THEN CASE WHEN json_valid(value) THEN json_extract(value,'$.result.failure_reason') END END
                    FROM state_meta WHERE key=?""",("gateway.admission.result.v1."+aid,)).fetchone()
                failures.append((owners[logical],aid,dict(submission_id=submission,
                    failure_code=receipt_code(result[0] if result else None))))
                continue
            # The settled result can compact the assistant text out of its
            # embedded message list. Only the committed row owns its timestamp.
            row=db.execute("""SELECT m.id,m.timestamp,m.content,m.active
                           FROM state_meta s JOIN messages m
                           ON m.id=json_extract(s.value,'$.result.persisted_turn.final_assistant_row_id')
                           WHERE s.key=? AND m.role='assistant'""",
                           ("gateway.admission.result.v1."+aid,)).fetchone()
            if not row or not row[1] or not isinstance(row[2],str) or not row[2].strip():
                continue
            at=datetime.fromtimestamp(row[1],timezone.utc).isoformat()
            result=dict(id=str(row[0]),role="assistant",text=row[2],
                        created_at=at,submission_id=submission,settled=True)
            if row[3] != 1:
                # A restart may deliver the terminal receipt *after* compaction.
                # An inactive reply by itself still cannot be published.
                if not can_remap:
                    continue
                replacement = db.execute("""SELECT n.id FROM messages o JOIN messages n
                    ON (n.session_id,n.message_uid)=(o.session_id,o.message_uid)
                    WHERE o.id=? AND o.compacted=1 AND n.active=1""", (row[0],)).fetchone()
                if not replacement:
                    continue
                pending.setdefault(logical, []).append((replacement[0], aid, result))
                continue
            final.append((owners[logical],aid,result))
    # Rebuild the observed set in bounded pages after restarting a long-running
    # profile. Do not rescan the profile once for every historical answer.
    for logical, candidates in pending.items():
        for start in range(0, len(candidates), 100):
            page = candidates[start:start+100]
            links = compaction_links(home, logical, [entry[0] for entry in page])
            for new, aid, result in page:
                link = links.get(str(new))
                if (link and result["id"] in link["previous"] and link["role"] == "assistant"
                        and link.get("submission_id") == result["submission_id"]):
                    result.update(id=str(new), lineage=link)
                    final.append((owners[logical],aid,result))
    return failures + sorted(final,key=lambda entry:entry[2]["created_at"])


class NativeHistoryWatcher:
    """Import committed transcript changes even while every client is offline."""
    def __init__(self,engine):
        self.engine=engine
        self.seen={}
        self.settled={}

    def poll(self,account):
        backend=self.engine.backend
        directory=backend.directory
        with directory.locks[account]:
            rows=backend.native_inventory(account)
            if rows is None:
                return
            bound=directory.refresh(self.engine.store,account,rows)
        fingerprints={r["stored"]:(r["stored"],r["last_row"],r["revision"],r["activity"]) for r in rows}
        logical={r["stored"]:r["logical"] for r in rows}
        owners={logical[stored]:cid for cid,stored in bound.items()}
        seen=self.settled.setdefault(account,set())
        for cid,aid,result in backend.native_settled(account,owners,seen):
            if "failure_code" in result:
                if self.engine.accept_native_failure(account,cid,aid,result):
                    seen.add(aid)
            elif self.engine.accept_native_result(account,cid,result):
                seen.add(aid)
        for cid,stored in bound.items():
            if self.engine.closing.is_set():
                return
            value=fingerprints[stored]
            if self.seen.get((account,cid))!=value:
                if not self.engine.sync_history(account,[cid]):
                    self.seen[account,cid]=value

    def run(self):
        while not self.engine.closing.is_set():
            for account in self.engine.backend.accounts:
                try:
                    self.poll(account)
                except Exception:
                    logging.getLogger(__name__).exception("Native history poll failed for %s",account)
            self.engine.closing.wait(2)
