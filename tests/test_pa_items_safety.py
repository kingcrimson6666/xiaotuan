import sqlite3
import unittest

from assistant import items


class Safety(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        items.initialize(self.db)
        self.t = "2026-11-02T10:00:00+08:00"
        self.seq = 0

    def send(self, text, cid="c", time=None):
        self.seq += 1
        items.ingest(self.db, "a", cid, str(self.seq), "user", text, time or self.t)

    def rows(self):
        return items.listing(self.db, "a", self.t)

    def test_proposal_needs_evidence_of_display(self):
        self.send("我答应小林交方案")
        self.send("好")
        row, = self.rows()
        self.assertEqual(row["status"], "pending")
        items.present(self.db, "a", "c", row["id"], self.t)
        self.send("好", "other")
        self.assertEqual(self.rows()[0]["status"], "pending")
        self.send("好")
        self.assertEqual(self.rows()[0]["status"], "active")

    def test_proposal_ambiguity_and_expiry(self):
        self.send("我答应小林交方案和预算")
        for item in self.rows():
            items.present(self.db, "a", "c", item["id"], self.t)
        self.send("好")
        self.assertEqual([x["status"] for x in self.rows()], ["pending", "pending"])
        items.present(self.db, "a", "c", self.rows()[0]["id"], self.t)
        self.send("好", time="2026-11-02T11:00:00+08:00")
        self.assertEqual([x["status"] for x in self.rows()], ["pending", "pending"])

    def test_credential_quoted_and_indirect_instruction_rejected(self):
        for text in ("明天上午9点提醒我更改密码123456", "部门通知：明天上午9点提醒我交表",
                     "他让我明天上午9点提醒我交表", "你昨天说过明天上午9点提醒我交表", "明天上午9点提醒我交表吗",
                     "我打算让你明天上午9点提醒我交表", "举例，明天上午9点提醒我交表",
                     "会议纪要：明天上午9点提醒我交表", "不要帮我跟进周五的评审"):
            self.send(text)
        self.assertEqual(self.rows(), [])

    def test_unrelated_project_change_and_completion_cannot_mutate_task(self):
        self.send("天河周五15点评审，提前一天上午9点提醒我。")
        self.send("明月评审改到周四上午9点。", "other")
        self.send("明月评审已经交付", "other")
        row, = self.rows()
        self.assertEqual((row["revision"], row["status"]), (1, "active"))

    def test_constraints_cannot_be_extended_by_expired_acceptance(self):
        self.send("就这周，工作日晚上九点以后别排学习")
        row, = self.rows()
        with self.assertRaises(ValueError):
            items.command(self.db, "a", "snooze", row["id"], {"minutes": 1}, self.t)
        with self.assertRaises(ValueError):
            items.command(self.db, "a", "resume", row["id"], {}, "2026-11-09T09:00:00+08:00")

    def test_parser_treats_partial_times_as_unresolved(self):
        self.send("9点提醒我出门")
        self.send("明天周会上讨论材料")
        row, = self.rows()
        self.assertEqual(row["status"], "needs_time")
        self.assertEqual(row["remind_at"], None)

    def test_timed_reschedule_must_not_duplicate(self):
        self.send("明天上午9点提醒我交材料")
        self.send("交材料改到明天下午3点提醒我")
        row, = self.rows()
        self.assertEqual(row["remind_at"], "2026-11-03T15:00:00+08:00")

    def test_wait_condition_released_when_quote_arrives(self):
        self.send("小赵答应明天报价，后天还没记录就问我一次")
        self.send("收到小赵的报价，750元", "x")
        self.assertEqual(list(items.tick(self.db, "a", "2026-11-04T10:00:00+08:00")), [])

    def test_ambiguous_stop_suspends_all_and_resumes_none(self):
        self.send("明天上午9点提醒我交材料")
        self.send("明天上午9点提醒我写报告")
        self.send("这件事停掉")
        self.assertEqual([r["status"] for r in self.rows()], ["paused", "paused"])
        self.send("恢复")
        self.assertEqual(list(items.tick(self.db, "a", "2026-11-03T09:00:00+08:00")), [])

    def test_draft_failure_and_offline_conditions(self):
        self.send("帮我准备年度汇报草稿")
        self.send("帮我准备计划书草稿")
        a, b = self.rows()
        for item in (a, b):
            items.prepare_failed(self.db, "a", item["id"], item["revision"], "timeout", self.t)
        self.assertEqual(items.ready_preparations(self.db, "a", self.t), [])
        t1 = "2026-11-02T10:00:10+08:00"
        t2 = "2026-11-02T10:01:10+08:00"
        self.assertEqual(len(items.ready_preparations(self.db, "a", t1)), 2)
        items.command(self.db, "a", "stop", a["id"], {}, t1)
        b, = items.ready_preparations(self.db, "a", t1)
        items.prepare_failed(self.db, "a", b["id"], b["revision"], "timeout", t1)
        self.assertEqual(items.ready_preparations(self.db, "a", t1), [])
        b, = items.ready_preparations(self.db, "a", t2)
        items.prepare_failed(self.db, "a", b["id"], b["revision"], "timeout", t2)
        self.assertEqual(items.ready_preparations(self.db, "a", "2026-11-02T11:00:00+08:00"), [])
        self.assertEqual(next(x for x in self.rows() if x["id"] == b["id"])["attempts"], 3)

    def test_regular_chat_without_task_evidence_avoids_loading_full_history(self):
        self.send("我答应小张给预算")
        sql = []
        self.db.set_trace_callback(sql.append)
        try:
            self.send("下午好，今天天气怎么样")
        finally:
            self.db.set_trace_callback(None)
        self.assertFalse([statement for statement in sql if "FROM pa_items" in statement])

    def test_recurring_weekly_reminder_and_timed_consent(self):
        self.send("每周一上午九点提醒我报销")
        self.assertEqual(len(list(items.tick(self.db, "a", "2026-11-09T09:00:00+08:00"))), 1)
        self.assertEqual(len(list(items.tick(self.db, "a", "2026-11-16T09:00:00+08:00"))), 1)

    def test_self_plan_without_delegation_does_not_authorize_draft(self):
        self.send("我准备一份汇报草稿")
        self.send("我每周一上午九点自己复盘学习目标")
        self.assertFalse([r for r in self.rows() if r["scope"]])

    def test_simple_revocation_and_quiet_snooze(self):
        self.send("明天上午九点提醒我交材料")
        self.send("以后不要再提醒我交材料")
        self.assertEqual(self.rows()[0]["status"], "stopped")
        self.assertEqual(list(items.tick(self.db, "a", "2026-11-03T09:00:00+08:00")), [])

    def test_invalid_date_or_zone_must_not_schedule(self):
        self.send("2027年2月29日上午九点提醒我归档")
        self.send("请按Mars/Olympus时间明天上午9点提醒我归档")
        self.assertTrue(all(r["status"] == "needs_time" for r in self.rows()))
        self.assertEqual(len(self.rows()), 2)

    def test_forget_session_including_unclassified_inputs(self):
        self.send("帮我关注换机报价")
        self.send("明天上午9点提醒我交材料", "other")
        items.forget_session(self.db, "a", "c")
        row, = self.rows()
        self.assertEqual(row["cid"], "other")

    def test_pending_title_cannot_inject_sensitive_values_by_split(self):
        self.send("明天上午九点提醒我交预算")
        row, = self.rows()
        with self.assertRaises(ValueError):
            items.command(self.db, "a", "split", row["id"], {"titles": ["提交", "密码 ABC123"]}, self.t)
