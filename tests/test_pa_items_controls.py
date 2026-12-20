import sqlite3
import unittest

from assistant import items


START = "2026-11-02T10:00:00+08:00"
DUE = "2026-11-03T09:00:00+08:00"


class ControlBoundaries(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        items.initialize(self.db)

    def create(self, cid, source, title="交材料", account="a"):
        items.ingest(self.db, account, cid, source, "user", "明天9点提醒我" + title, START)

    def test_only_affected_cid_is_held_and_release_is_idempotent(self):
        self.create("held", "1")
        self.create("open", "2")
        self.create("held", "1", account="b")
        result, = items.tick(self.db, "a", DUE, blocked_cids={"held"})
        self.assertEqual(result["cid"], "open")
        self.assertEqual(len(items.tick(self.db, "b", DUE)), 1)
        self.assertEqual(items.tick(self.db, "a", DUE, blocked_cids=["held"]), [])
        result, = items.tick(self.db, "a", DUE, blocked_cids=())
        self.assertEqual(result["cid"], "held")
        self.assertEqual(items.tick(self.db, "a", DUE), [])

    def test_held_batch_never_starves_other_sessions(self):
        for n in range(105):
            items.ingest(self.db, "a", "held", str(n), "user", f"明天8点提醒我补第{n}份简报", START)
        self.create("open", "free")
        result, = items.tick(self.db, "a", DUE, blocked_cids={"held"})
        self.assertEqual(result["cid"], "open")

    def test_disabled_conversation_may_stop_without_storing_text(self):
        self.create("hidden", "1")
        self.create("other", "2", "写文档")
        self.create("hidden", "1", account="b")
        for _ in range(2):
            items.control_only(self.db, "a", "hidden", "3", "这件事停掉，私密备注X872", START)
        row = next(r for r in items.listing(self.db, "a", DUE) if r["cid"] == "hidden")
        self.assertEqual((row["status"], row["revision"]), ("stopped", 2))
        self.assertNotIn("私密备注X872", "\n".join(self.db.iterdump()))
        self.assertEqual([r["cid"] for r in items.tick(self.db, "a", DUE)], ["other"])
        self.assertEqual(len(items.tick(self.db, "b", DUE)), 1)

    def test_control_rejects_creation_and_authorization_from_hidden_text(self):
        self.create("hidden", "1")
        for n, text in enumerate(("帮我关注换机报价", "同意", "材料改到周三9点", "明天9点提醒我写报告",
                                  "不要停止跟进", "如果我说停止跟进怎么办？", "引用：暂停跟进", "帮我延后两小时")):
            items.control_only(self.db, "a", "hidden", str(n + 2), text, START)
        row, = items.listing(self.db, "a", DUE)
        self.assertEqual(row["revision"], 1)
        self.assertEqual(row["remind_at"], DUE)

    def test_control_pause_can_only_reduce_authorization(self):
        self.create("hidden", "1")
        items.control_only(self.db, "a", "hidden", "2", "暂停跟进", START)
        items.control_only(self.db, "a", "hidden", "3", "恢复跟进", START)
        self.assertEqual(items.listing(self.db, "a", DUE)[0]["status"], "paused")
        self.assertEqual(items.tick(self.db, "a", DUE), [])

    def test_hidden_explicit_topic_can_stop_other_session(self):
        self.create("original", "1", "交预算")
        self.create("original", "2", "发材料")
        items.control_only(self.db, "a", "hidden", "3", "取消交预算的提醒", START)
        result, = items.tick(self.db, "a", DUE)
        self.assertIn("材料", result["text"])

    def test_hidden_stop_ambiguity_holds_all_no_guess(self):
        self.create("hidden", "1", "交预算")
        self.create("hidden", "2", "准备报告")
        items.control_only(self.db, "a", "hidden", "3", "这件事停掉", START)
        self.assertEqual([r["status"] for r in items.listing(self.db, "a", DUE)], ["paused", "paused"])
        self.assertEqual(items.tick(self.db, "a", DUE), [])

    def test_archived_notice_local_only_deduplicated_and_forgotten(self):
        self.create("archived", "1")
        result, = items.tick(self.db, "a", DUE)
        for _ in range(2):
            items.note_archived(self.db, "a", result["item_id"], result["text"], DUE)
        row, = items.listing(self.db, "a", DUE)
        self.assertEqual(row["notice"], result["text"])
        self.assertIn("归档", row["reason"])
        self.assertEqual(row["revision"], 3)
        with self.assertRaises(ValueError):
            items.note_archived(self.db, "b", result["item_id"], result["text"], DUE)
        self.assertEqual(items.tick(self.db, "a", DUE), [])
        items.forget(self.db, "a", "1")
        self.assertEqual(items.listing(self.db, "a", DUE), [])

    def test_archive_notice_rejected_after_revocation(self):
        self.create("archived", "1")
        result, = items.tick(self.db, "a", DUE)
        items.command(self.db, "a", "stop", result["item_id"], {}, DUE)
        with self.assertRaises(ValueError):
            items.note_archived(self.db, "a", result["item_id"], result["text"], DUE)
