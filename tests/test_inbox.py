"""Durable inbox watermarks, server ordering, account boundaries and cutover."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from store import Error, SCHEMA, Store


class Inbox(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "ledger.sqlite"
        self.store = Store(self.path)
        self.main = self.store.open("owner")["main_id"]
        self.now = datetime.now(timezone.utc) + timedelta(seconds=1)

    def history(self, cid, key, text, when=None, **extra):
        row = dict(id=key, role="assistant", text=text, created_at=(when or self.now).isoformat(), **extra)
        self.store.apply_history("owner", cid, [row], key)

    def child(self, title):
        return self.store.create("owner", title)["id"]

    def rows(self):
        return {c["id"]:c for c in self.store.open("owner")["conversations"]}

    def test_reply_order_replay_read_race_and_account_boundary(self):
        a, b = self.child("A"), self.child("B")
        self.history(b, "result-b", "预算全文")
        self.history(a, "result-a", "邀请全文")
        before = self.rows()
        self.assertEqual(self.store.open("owner")["recent_ids"], [self.main, a, b])
        self.assertTrue(before[a]["unread"] and before[b]["unread"])
        self.history(a, "result-a", "邀请全文")
        self.assertEqual(self.rows()[a]["latest_result_seq"], before[a]["latest_result_seq"])
        seq = before[b]["latest_result_seq"]
        source = self.store.source("owner", before[b]["result_record_id"])
        self.assertEqual((source["result_seq"],source["native_row_id"]), (seq,"result-b"))
        self.store.mark_read("owner",b,seq)
        self.history(b, "b2", "新版本", self.now + timedelta(seconds=2))
        self.assertTrue(self.store.mark_read("owner",b,seq)["unread"])
        self.assertTrue(self.rows()[a]["unread"])
        with self.assertRaises(Error):
            self.store.mark_read("other",b,seq)
        with self.assertRaises(Error):
            self.store.mark_read("owner",a,seq)
        self.store = Store(self.path)
        self.assertEqual(self.store.open("owner")["recent_ids"], [self.main,b,a])

    def test_historical_row_discovered_after_live_result_never_clears_live(self):
        c = self.child("历史")
        old = self.now - timedelta(days=60)
        self.history(c, "live", "本次")
        recent = self.rows()[c]
        self.history(c, "cold", "冷历史", old)
        seen = self.store.timeline("owner",c)["items"][-1]["result_seq"]
        self.assertLess(seen,recent["latest_result_seq"])
        self.assertTrue(self.store.mark_read("owner",c,seen)["unread"])
        self.assertEqual(self.rows()[c]["result_record_id"],recent["result_record_id"])
        self.assertEqual(self.rows()[c]["last_reply_at"],self.now.isoformat())

    def test_tied_replies_keep_order_after_read_rename_replay_and_restart(self):
        a, b, first, second = [self.child(name) for name in ("甲", "乙", "丙", "丁")]
        self.store.set_pins("owner", [second, first])
        self.history(b, "budget", "预算")
        self.history(a, "invite", "邀请")
        expected = [self.main, second, first, a, b]
        self.assertEqual(self.store.open("owner")["recent_ids"], expected)
        row = self.rows()[b]
        self.store.mark_read("owner", b, row["latest_result_seq"])
        self.store.patch("owner", b, row["version"], title="新标题")
        self.history(b, "budget", "预算")
        self.assertEqual(Store(self.path).open("owner")["recent_ids"], expected)

    def test_search_page_counts_visibility_boundaries_and_metadata(self):
        visible = self.child("one")
        other = self.child("Two keyword")
        hidden = self.child("Hidden keyword")
        self.history(visible, "row", "The KEYWORD appears here")
        self.history(visible, "row2", "The keyword appears twice")
        with self.store.tx(True) as db:
            db.execute("INSERT INTO inbox_native_unavailable VALUES(?,?)", ("owner", hidden))
        self.store.open("neighbor")
        self.store.create("neighbor", "keyword")
        for query in ("   ", "  keyword ", "KEYWORD"):
            for offset in (0, 1, 2, 1000):
                page = self.store.search_conversations("owner", query, offset, 1)
                self.assertEqual(page["total"], 2)
                self.assertEqual([c["id"] for c in page["conversations"]],
                                 [visible, other][offset:offset + 1])
                for row in page["conversations"]:
                    self.assertEqual(row, self.rows()[row["id"]])
        for offset in (0, 100):
            self.assertEqual(self.store.search_conversations("owner", "no match", offset)["total"], 0)
        for offset, limit in ((True, 1), (-1, 3), (2**63, 1), (0, True), (0, "5"), (0, 501)):
            with self.assertRaises(Error) as caught:
                self.store.search_conversations("owner", "", offset, limit)
            self.assertEqual(caught.exception.status, 400)

    def test_search_uses_one_message_pass_for_first_page(self):
        import inbox
        cid = self.child("One")
        self.history(cid, "r", "needle in a haystack")
        probes = []
        def instr(text, query):
            if text.startswith("needle"):
                probes.append(text)
            return text.find(query) + 1
        with self.store.tx() as db:
            db.create_function("instr", 2, instr)
            page = inbox.search_page(db, "owner", "needle", 0, 1)
            self.assertEqual((page["total"], len(probes)), (1, 1))
            inbox.search_page(db, "owner", "", 0, 1)
            self.assertEqual(len(probes), 1)

    def test_directory_union_and_scoped_message_search(self):
        ids = [self.child("预算") for i in range(100)]
        self.assertEqual(self.store.open("owner")["recent_ids"],[self.main]+ids[-15:][::-1])
        self.store.set_pins("owner",[ids[0],ids[1],ids[0]])
        self.store.set_pins("owner",[],initialize_only=True)
        self.history(ids[0],"old-one","萧山会议")
        self.history(ids[2],"old-two","同日萧山")
        row=self.rows()[ids[2]]
        self.store.patch("owner",ids[2],row["version"],archived=True)
        workspace = self.store.open("owner")
        self.assertEqual(workspace["pinned_ids"],ids[:2])
        self.assertEqual(workspace["recent_ids"][:3],[self.main,*ids[:2]])
        self.assertNotIn(ids[2],workspace["recent_ids"])
        page=self.store.search_conversations("owner","萧山",1,1)
        self.assertEqual((len(page["conversations"]),page["total"]),(1,2))
        self.assertEqual(self.store.search_conversations("other","萧山",0,25)["total"],0)
        self.assertTrue(self.rows()[ids[2]]["unread"])

    def test_old_live_row_discovered_late_cannot_acknowledge_newer_reply(self):
        cid=self.child("重连")
        self.history(cid,"new","新答复",self.now+timedelta(minutes=1))
        self.history(cid,"older","更早的答复",self.now)
        late=self.store.timeline("owner",cid)["items"][-1]
        self.assertTrue(self.store.mark_read("owner",cid,late["result_seq"])["unread"])
        current=self.rows()[cid]["latest_result_seq"]
        self.assertFalse(self.store.mark_read("owner",cid,current)["unread"])

    def test_failure_progress_and_partial_transcripts_do_not_notify(self):
        cid = self.child("测试")
        for key,extra in enumerate([{"status":"failed"},{"tool_calls":[{"name":"test"}]},
                                    {"partial":True},{"display_kind":"hidden"},{"truncated":True}]):
            self.history(cid,str(key),"中间片段",**extra)
        self.assertFalse(self.rows()[cid]["unread"])

    def test_v1_cutover_reopen_preserves_old_history_and_one_new_result(self):
        legacy=self.path.with_name("v1.sqlite")
        old=(self.now-timedelta(days=60)).isoformat()
        with closing(sqlite3.connect(legacy)) as db, db:
            db.executescript(SCHEMA)
            db.execute("PRAGMA user_version=1")
            for cid,kind in (("main","main"),("topic","child")):
                db.execute("INSERT INTO conversations VALUES('owner',?,?, 'main',?,'',0,1,?)",(cid,kind,cid,old))
                db.execute("INSERT INTO requests VALUES('owner',?,?,?,'[]','UTC',?)",(cid,cid,"旧问题",old))
                db.execute("INSERT INTO records VALUES('owner',?,?,?,NULL,'assistant',?,?,1,'history')",
                           (cid,cid,cid,"旧答复",old))
                db.execute("INSERT INTO timeline_items(account,conversation_id,record_id) VALUES('owner',?,?)",(cid,cid))
        upgraded=Store(legacy)
        self.assertEqual(upgraded.source("owner","main")["text"],"旧答复")
        with upgraded.tx() as db:
            cutover=db.execute("SELECT at FROM inbox_cutover").fetchone()[0]
        self.assertFalse(upgraded.open("owner")["conversations"][1]["unread"])
        row=dict(id="crossing",role="assistant",text="交界回复",created_at=cutover)
        upgraded.apply_history("owner","topic",[row],"end")
        reopened=Store(legacy)
        reopened.apply_history("owner","topic",[row],"end")
        new=reopened.open("owner")["conversations"][1]
        self.assertTrue(new["unread"])
        self.assertEqual(len(reopened.timeline("owner","topic")["items"]),2)
        reopened.mark_read("owner","topic",new["latest_result_seq"])
        self.assertFalse(Store(legacy).open("owner")["conversations"][1]["unread"])
