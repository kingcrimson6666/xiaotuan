"""Real Hermes rewrites active row IDs during in-place context compaction."""
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from assistant_support import Fixture
from hermes_backend import HermesBackend
from native_sync import compaction_links, inventory, settled_rows
from security.gateway_transport import GatewayBroker


class NativeLineage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = sqlite3.connect(self.home / "state.db")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE messages(id INTEGER PRIMARY KEY,session_id TEXT,message_uid TEXT,role TEXT,
                content TEXT,timestamp REAL,active INTEGER,compacted INTEGER);
            CREATE TABLE state_meta(key TEXT PRIMARY KEY,value TEXT);
            CREATE TABLE session_admissions(seq INTEGER PRIMARY KEY,admission_id TEXT,target_session_id TEXT,
                request_id TEXT,status TEXT,outcome TEXT);
            CREATE TABLE sessions(id TEXT PRIMARY KEY,source TEXT,created_source TEXT,parent_session_id TEXT,
                user_id TEXT,title TEXT,archived INTEGER,hidden INTEGER,last_activity_at REAL,started_at REAL,
                runtime_revision INTEGER);
            INSERT INTO sessions VALUES('s','desktop','desktop',NULL,NULL,'会议',0,0,2,1,3);
            INSERT INTO messages VALUES
              (1,'s','uid-a','user','重复问题',1,0,1),(2,'s','uid-b','assistant','回答',2,0,1),
              (3,'s','uid-a','user','重复问题',1,0,1),(4,'s','uid-b','assistant','回答',2,0,1),
              (5,'s','uid-a','user','重复问题',1,1,0),(6,'s','uid-b','assistant','回答',2,1,0),
              (7,'s','uid-new','user','重复问题',1,1,0),(8,'other','uid-b','assistant','回答',2,1,0);
            INSERT INTO session_admissions VALUES(1,'ad','s','proof','terminal','completed');
            INSERT INTO state_meta VALUES('gateway.admission.result.v1.ad',
              '{"result":{"persisted_turn":{"user_row_id":1,"final_assistant_row_id":2}}}');
        """)
        self.broker = GatewayBroker(self.home, 9121, product_uid=42, helper_uid=43)
        self.req = dict(method="lineage", home=str(self.home), logical="s", row_ids=[5, 6, 7, 8])

    def test_repeated_compaction_resolves_only_scoped_stable_identity(self):
        expected = {"5": dict(previous=["1", "3"], role="user", submission_id="proof"),
                    "6": dict(previous=["2", "4"], role="assistant", submission_id="proof")}
        self.assertEqual(self.broker.dispatch(self.req, 42), expected)
        self.assertEqual(compaction_links(self.home, "elsewhere", [5, 6]), {})
        with self.db:
            self.db.execute("UPDATE sessions SET hidden=1")
        self.assertEqual(compaction_links(self.home, "s", [5, 6]), {})

    def test_lineage_is_not_a_client_or_helper_capability(self):
        for uid, changes in [(43, {}), (45, {}), (42, dict(home="elsewhere")), (42, dict(extra=True)),
                             (42, dict(row_ids=[True])), (42, dict(row_ids=[5] * 101)),
                             (42, dict(row_ids=[2**63])), (42, dict(row_ids=[]))]:
            with self.subTest(uid=uid, changes=changes), self.assertRaises(PermissionError):
                self.broker.dispatch({**self.req, **changes}, uid)
        fake = HermesBackend._row(dict(row_id=5, timestamp=1, role="user", text="x",
                                      lineage={"previous": ["1"]}, display_metadata={"lineage": {}}))
        self.assertNotIn("lineage", fake)

    def test_first_observation_after_compaction_requires_success_and_content_identity(self):
        entry, = settled_rows(self.home, {"s": "child"}, set())
        self.assertEqual((entry[0], entry[1], entry[2]["id"]), ("child", "ad", "6"))
        self.assertEqual(entry[2]["lineage"]["previous"], ["2", "4"])
        self.assertEqual(settled_rows(self.home, {"s": "child"}, {"ad"}), [])
        with self.db:
            self.db.execute("UPDATE session_admissions SET outcome='cancelled'")
        self.assertEqual(settled_rows(self.home, {"s": "child"}, set()), [])
        self.assertNotIn("submission_id", compaction_links(self.home, "s", [6])["6"])
        with self.db:
            self.db.execute("UPDATE session_admissions SET outcome='completed'")
            self.db.execute("UPDATE messages SET content='edited' WHERE id=6")
        self.assertEqual(compaction_links(self.home, "s", [6]), {})
        self.assertEqual(settled_rows(self.home, {"s": "child"}, set()), [])

    def test_ambiguous_active_rows_or_receipts_never_resolve(self):
        with self.db:
            self.db.execute("UPDATE messages SET active=1 WHERE id=4")
        self.assertEqual(compaction_links(self.home, "s", [6]), {})
        with self.db:
            self.db.execute("UPDATE messages SET active=0 WHERE id=4")
            self.db.execute("INSERT INTO session_admissions VALUES(2,'ad2','s','bad','terminal','completed')")
            self.db.execute("INSERT INTO state_meta SELECT 'gateway.admission.result.v1.ad2',value FROM state_meta")
        with self.assertRaises(ValueError):
            compaction_links(self.home, "s", [5, 6])

    def test_summary_carrier_requires_the_original_display_identity_order_and_user_uid(self):
        self.db.executescript("""
            ALTER TABLE messages ADD COLUMN _compressed_summary INTEGER DEFAULT 0;
            ALTER TABLE messages ADD COLUMN display_identity BLOB;
            ALTER TABLE messages ADD COLUMN display_order INTEGER;
            UPDATE messages SET display_identity=zeroblob(32),display_order=1;
            UPDATE messages SET content='internal summary + 重复问题' WHERE id=5;
        """)
        self.assertEqual(compaction_links(self.home, "s", [5]), {})
        with self.db:
            self.db.execute("UPDATE messages SET _compressed_summary=1 WHERE id=5")
        link = compaction_links(self.home, "s", [5])["5"]
        self.assertEqual(link, dict(role="user", submission_id="proof", previous=["1", "3"]))
        for mismatch in ["display_order=2", "display_identity=randomblob(32)", "display_identity=NULL",
                         "message_uid='unrelated'", "timestamp=7"]:
            with self.subTest(mismatch=mismatch):
                self.db.execute("UPDATE messages SET " + mismatch + " WHERE id=5")
                self.db.commit()
                self.assertEqual(compaction_links(self.home, "s", [5]), {})
                with self.db:
                    self.db.execute("""UPDATE messages SET display_identity=zeroblob(32),
                        display_order=1,message_uid='uid-a',timestamp=1 WHERE id=5""")
        with self.db:
            self.db.execute("UPDATE messages SET _compressed_summary=1,content='different' WHERE id=6")
        self.assertEqual(settled_rows(self.home, {"s": "child"}, set()), [])

    def test_archived_display_generation_is_visible_only_until_replaced_or_removed(self):
        with self.db:
            self.db.execute("UPDATE messages SET active=0,compacted=1 WHERE id=5")
        self.assertEqual(list(compaction_links(self.home, "s", [1, 3, 5])), ["5"])
        with self.db:
            self.db.execute("INSERT INTO messages VALUES(9,'s','uid-a','user','重复问题',1,0,0)")
        self.assertEqual(compaction_links(self.home, "s", [1, 3, 5, 9]), {})

    def test_catalogue_does_not_expose_an_internal_summary(self):
        self.assertEqual(inventory(self.home)[0]["recent"], "重复问题")
        self.db.executescript("""
            ALTER TABLE messages ADD COLUMN _compressed_summary INTEGER DEFAULT 0;
            UPDATE messages SET content='internal summary + repeated question',_compressed_summary=1 WHERE id=7;
        """)
        self.assertIsNone(inventory(self.home)[0]["recent"])

    def test_backend_enriches_only_from_the_verified_transport(self):
        backend = HermesBackend({"database": str(self.home / "pa.sqlite"),
                                 "accounts": {"owner": {"hermes_home": str(self.home)}}})
        rows = [dict(row_id=str(n), role="user") for n in (5, 7)]
        with patch.object(backend, "_binding", return_value="s"), \
                patch.object(backend, "_history", return_value=dict(rows=rows)):
            page = backend.history("owner", "child")
        self.assertEqual(page["rows"][0]["lineage"]["submission_id"], "proof")
        self.assertNotIn("lineage", page["rows"][1])

    def test_cold_start_checks_more_than_one_page_of_settled_replies(self):
        with self.db:
            for i in range(100):
                old = 1000 + 2*i
                self.db.executemany("INSERT INTO messages VALUES(?,'s',?,'assistant','回答',2,?,?)",
                                    [(old, str(old), 0, 1), (old+1, str(old), 1, 0)])
                self.db.execute("INSERT INTO session_admissions VALUES(?,?,'s',?,'terminal','completed')",
                                (i+2, str(old), "submit"+str(old)))
                self.db.execute("INSERT INTO state_meta VALUES(?,?)", ("gateway.admission.result.v1."+str(old),
                                json.dumps({"result": {"persisted_turn": {"final_assistant_row_id": old}}})))
        with patch("native_sync.compaction_links", wraps=compaction_links) as links:
            settled = settled_rows(self.home, {"s": "child"}, set())
            self.assertEqual(links.call_count, 2)
            self.assertEqual(len(set(entry[2]["id"] for entry in settled)), 101)


class HistoryRekey(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.close)
        self.f.set_time((datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat())
        self.cid = self.f.child("读书会")
        self.at = self.f.now.isoformat()

    def query(self, sql, args=()):
        with self.f.store.tx() as db:
            return [tuple(r) for r in db.execute(sql, args)]

    def snapshot(self):
        return {name: self.query("SELECT * FROM " + name + " ORDER BY rowid")
                for name in ("timeline_items", "records", "inbox_results", "inbox_reads", "pa_mem_sources",
                             "pa_input", "pa_delivery", "pa_answer_origin", "pa_mem_facts", "pa_mem_terms")}

    def pair(self, start, text="读书会在云杉厅", answer="确认在云杉厅"):
        f = self.f
        f.send("读书会", text)
        job = f.engine.claim()
        f.engine.finish(job, "completed", answer=answer)
        rows = [dict(id=str(start), text=text, role="user", created_at=self.at, submission_id=job["id"]),
                dict(id=str(start+1), text=answer, role="assistant", created_at=self.at,
                     submission_id=job["id"], settled=True)]
        f.store.apply_history("a", self.cid, rows, "initial")
        f.drain()
        seq, = self.query("SELECT max(seq) FROM inbox_results")[0]
        f.store.mark_read("a", self.cid, seq)
        return rows

    def rewrite(self, rows, offset=100, proof=True):
        result = []
        for row in rows:
            link = dict(previous=[row["id"]], role=row["role"])
            if row.get("submission_id"):
                link["submission_id"] = row["submission_id"]
            new = dict(id=str(int(row["id"])+offset), role=row["role"], text=row["text"],
                       created_at=row["created_at"], awaiting_settlement=row["role"] == "assistant")
            if proof:
                new["lineage"] = link
            result.append(new)
        return result

    def test_identical_turns_paginated_rebuild_restart_and_second_compaction(self):
        rows = self.pair(1) + self.pair(3)
        before = self.snapshot()
        new = self.rewrite(rows)
        self.f.store.apply_history("a", self.cid, new[:2], "pg1", reset=True, final=False)
        self.f.restart()
        self.f.store.apply_history("a", self.cid, new[2:], "pg2")
        self.f.store.apply_history("a", self.cid, self.rewrite(new), "pg3", reset=True)
        self.f.drain()
        self.assertEqual(before, self.snapshot())
        self.assertEqual(self.query("SELECT raw_id FROM history_rows ORDER BY raw_id"),
                         [("201",), ("202",), ("203",), ("204",)])
        self.assertEqual(self.query("SELECT raw_id FROM inbox_native_links ORDER BY raw_id"),
                         [("202",), ("204",)])

    def test_repair_already_rebuilt_projection_and_replay_is_idempotent(self):
        rows = sum((self.pair(i, text="第%d次读书会在云杉厅" % i) for i in range(1, 13, 2)), [])
        original = self.snapshot()
        self.f.store.apply_history("a", self.cid, self.rewrite(rows, proof=False), "old", reset=True)
        self.f.drain()
        damaged = self.snapshot()
        self.assertEqual(len(damaged["timeline_items"]), 18)
        copies = {r[1] for r in damaged["pa_mem_sources"]} - {r[1] for r in original["pa_mem_sources"]}
        self.assertEqual(len(copies), 6)
        for repeat in range(2):
            self.f.store.apply_history("a", self.cid, self.rewrite(rows), "fixed", reset=True)
            self.f.drain()
            repaired = self.snapshot()
            # Deleted sources keep a blocked tombstone, with no content or search index.
            self.assertEqual([r for r in repaired["pa_mem_sources"] if r[1] in copies],
                             [(*r[:-1], 1) for r in damaged["pa_mem_sources"] if r[1] in copies])
            repaired["pa_mem_sources"] = [r for r in repaired["pa_mem_sources"] if r[1] not in copies]
            self.assertEqual(repaired, original)
            self.assertEqual(self.query("SELECT count(*) FROM history_rows WHERE imported=0"), [(12,)])
            self.assertEqual(self.query("SELECT count(*) FROM inbox_native_links WHERE CAST(raw_id AS INT)>100"), [(6,)])

    def test_no_relearn_of_opt_out_and_no_second_reminder(self):
        rows = self.pair(1, "这条别记住，我在青桐路见客户") + self.pair(3, "明天上午九点提醒我提交读书会材料")
        before = self.snapshot()
        triggers = self.f.active_triggers()
        self.assertTrue(triggers)
        self.f.store.apply_history("a", self.cid, self.rewrite(rows), "new", reset=True)
        self.f.drain()
        self.assertEqual(self.f.active_triggers(), triggers)
        self.assertEqual(before, self.snapshot())

    def test_mismatched_receipt_aborts_whole_page_and_cursor(self):
        rows = self.rewrite(self.pair(1))
        rows[1]["lineage"]["submission_id"] = "different"
        before = self.snapshot()
        with self.assertRaises(ValueError):
            self.f.store.apply_history("a", self.cid, rows, "bad", reset=True)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(self.query("SELECT raw_id FROM history_rows ORDER BY raw_id"), [("1",), ("2",)])
        self.assertEqual(self.query("SELECT cursor FROM history_cursors WHERE conversation_id=?", (self.cid,)),
                         [('"initial"',)])

    def test_detached_memory_service_cannot_leave_an_indexed_ghost(self):
        rows = self.pair(1)
        self.f.store.apply_history("a", self.cid, self.rewrite(rows, proof=False), "old", reset=True)
        self.f.drain()
        damaged = self.snapshot()
        with patch.object(self.f.store, "assistant", None), self.assertRaises(ValueError):
            self.f.store.apply_history("a", self.cid, self.rewrite(rows), "fixed", reset=True)
        self.assertEqual(self.snapshot(), damaged)

    def test_native_only_keeps_record_and_unread_watermark_across_settlement_race(self):
        rows = [dict(id="1", role="user", created_at=self.at, text="报告", submission_id="native"),
                dict(id="2", role="assistant", created_at=self.at, text="做好了", submission_id="native", settled=True)]
        self.f.store.apply_history("a", self.cid, rows, "initial")
        self.f.drain()
        self.f.store.mark_read("a", self.cid, self.query("SELECT max(seq) FROM inbox_results")[0][0])
        initial = self.snapshot()
        changed = self.rewrite(rows)
        self.f.engine.accept_native_result("a", self.cid, dict(changed[1], settled=True, submission_id="native"))
        self.f.store.apply_history("a", self.cid, changed, "end", reset=True)
        self.f.drain()
        self.assertEqual(self.snapshot(), initial)
