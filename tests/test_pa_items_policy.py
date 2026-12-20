import sqlite3
import unittest

from assistant import items


class Policy(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        items.initialize(self.db)
        self.t = "2026-11-02T10:00:00+08:00"

    def test_account_policy_and_limits(self):
        items.set_policy(self.db, "a", {"mode": "secretary", "quiet_start": "21:00",
                                       "quiet_end": "09:00", "daily_limit": 2})
        for i in range(4):
            items.ingest(self.db, "a", "c", str(i), "user", f"项目{i}明天10点交付，帮我跟进", self.t)
        items.ingest(self.db, "a", "c", "extra", "user", "明天10点提醒我交报告", self.t)
        self.assertEqual(list(items.tick(self.db, "a", "2026-11-03T08:59:00+08:00")), [])
        results = list(items.tick(self.db, "a", "2026-11-03T10:00:00+08:00"))
        self.assertEqual(len(results), 3)
        self.assertEqual(list(items.tick(self.db, "a", "2026-11-03T10:01:00+08:00")), [])

    def test_quiet_hours_stop_exception_pending(self):
        items.ingest(self.db, "a", "c", "1", "user", "明天23点提醒我交报告", self.t)
        row, = items.listing(self.db, "a", self.t)
        self.assertEqual(row["status"], "pending")
        self.assertIn("静默", row["reason"])
        items.command(self.db, "a", "accept", row["id"], {}, self.t)
        self.assertEqual(len(list(items.tick(self.db, "a", "2026-11-03T23:00:00+08:00"))), 1)

    def test_manual_split_retains_evidence_without_duplicating_alerts(self):
        items.ingest(self.db, "a", "c", "1", "user", "明天9点提醒我整理文档", self.t)
        row, = items.listing(self.db, "a", self.t)
        items.command(self.db, "a", "split", row["id"], {"titles": ["文档一", "文档二"]}, self.t)
        children = items.listing(self.db, "a", self.t)
        self.assertEqual({x["title"] for x in children}, {"文档一", "文档二"})
        self.assertEqual({x["source_id"] for x in children}, {"1"})
        self.assertEqual(len(list(items.tick(self.db, "a", "2026-11-03T09:00:00+08:00"))), 1)

    def test_domain_policy_never_turns_a_clue_into_a_reminder(self):
        items.set_policy(self.db, "a", {"work_mode": "active", "life_mode": "quiet"})
        for sid, text in enumerate(("项目预算卡住了", "有空想换台电脑", "电脑内存又不够了", "明天9点提醒我喝水")):
            items.ingest(self.db, "a", "c", str(sid), "user", text, self.t)
        rows = items.listing(self.db, "a", self.t)
        self.assertEqual(len(rows), 2)
        suggestion, = [row for row in rows if row["status"] == "pending"]
        self.assertEqual(suggestion["scope"], [])
        self.assertEqual(suggestion["domain"], "work")
        message, = items.tick(self.db, "a", "2026-11-03T09:00:00+08:00")
        self.assertIn("喝水", message["text"])

    def test_one_pending_proposal_for_two_distinct_clues_and_silence_after_decline(self):
        for sid, text in enumerate(("有空想换台电脑", "有空想换台电脑")):
            items.ingest(self.db, "a", "c", str(sid), "user", text, self.t)
        self.assertEqual(items.listing(self.db, "a", self.t), [])
        items.ingest(self.db, "a", "x", "3", "user", "电脑内存又不够了", self.t)
        item, = items.listing(self.db, "a", self.t)
        self.assertEqual(item["status"], "pending")
        self.assertEqual(item["scope"], [])
        items.command(self.db, "a", "reject", item["id"], {}, self.t)
        items.ingest(self.db, "a", "x", "4", "user", "新电脑有报价了", self.t)
        self.assertEqual([row["status"] for row in items.listing(self.db, "a", self.t)], ["rejected"])
        self.assertEqual(items.tick(self.db, "a", "2026-11-03T09:00:00+08:00"), [])

    def test_expired_clue_does_not_connect_to_future_purchase(self):
        items.ingest(self.db, "a", "c", "1", "user", "有空想换台电脑", self.t)
        items.ingest(self.db, "a", "x", "2", "user", "电脑内存又不够了", "2026-11-17T10:00:00+08:00")
        self.assertEqual(items.listing(self.db, "a", "2026-11-17T10:00:00+08:00"), [])
