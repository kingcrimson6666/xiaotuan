import sqlite3
import unittest

from assistant import items


def at(day=2, time="10:00"):
    return f"2026-11-{day:02}T{time}:00+08:00"


class Items(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        items.initialize(self.db)
        self.seq = 0

    def send(self, text, day=2, cid="c", role="user", sid=None, time="10:00"):
        self.seq += 1
        items.ingest(self.db, "a", cid, sid or str(self.seq), role, text, at(day, time))

    def rows(self, day=2):
        return items.listing(self.db, "a", at(day))

    def tick(self, day, time="09:00"):
        return list(items.tick(self.db, "a", at(day, time)))

    def act(self, item, action, day=2, **kwargs):
        return items.command(self.db, "a", action, item["id"], kwargs, at(day))

    def test_review_rescheduled_across_chats_and_completed(self):
        self.send("我答应小林在周五 15 点的评审前把繁星预算给她。帮我跟进，提前一天上午 9 点提醒，先整理一份草稿。")
        first, = self.rows()
        self.assertEqual((first["owner"], first["recipient"], first["project"]), ("我", "小林", "繁星"))
        self.assertEqual(first["due_at"], at(6, "15:00"))
        self.assertEqual(first["remind_at"], at(5, "09:00"))
        self.assertIn("预算", first["draft"])
        self.send("云杉周五15点评审，提前一天上午9点提醒我。")
        for _ in range(2):
            self.send("繁星那场评审提前到周四下午三点。", 3, "other", sid="moved")
        self.send("繁星评审改到周五下午三点。", 2, "other")
        row = next(x for x in self.rows(3) if x["id"] == first["id"])
        self.assertEqual(row["due_at"], at(5, "15:00"))
        self.assertEqual(row["remind_at"], at(4, "09:00"))
        self.assertEqual(row["history"][-1]["source_id"], "moved")
        self.assertEqual(self.tick(4, "08:59"), [])
        result, = self.tick(4)
        self.assertEqual(result["cid"], "c")
        for s in ("草稿", "缺", "2026-11-05", "提前"):
            self.assertIn(s, result["text"])
        self.send("收到", 4)
        self.assertEqual(self.tick(4, "09:01"), [])
        self.send("预算表已经发给小林了。", 4, "other")
        self.assertEqual(next(x for x in self.rows(4) if x["id"] == first["id"])["status"], "completed")
        self.assertEqual([x["item_id"] for x in self.tick(5)], [next(x for x in self.rows(5) if x["project"] == "云杉")["id"]])
        self.assertEqual(self.tick(6, "16:00"), [])

    def test_commitments_no_consent(self):
        for text in ("我答应小王交方案", "小王答应我给报价", "如果我答应了呢", "替我写一段承诺书", "好"):
            self.send(text)
        self.assertCountEqual([(x["owner"], x["status"]) for x in self.rows()], [("我", "pending"), ("小王", "pending")])
        self.assertEqual(self.tick(9), [])

    def test_separate_deliverables_and_correction(self):
        self.send("我答应小王交云帆项目的预算和方案")
        self.send("云帆方案改到周五下午两点交", 3, "x")
        self.send("云帆方案负责人改为小李", 3, "x")
        budget, proposal = sorted(self.rows(3), key=lambda x: "方案" in x["title"])
        self.assertIsNone(budget["due_at"])
        self.assertEqual((proposal["owner"], proposal["due_at"]), ("小李", at(6, "14:00")))
        self.assertEqual(budget["project"], "云帆")
        self.assertEqual(proposal["project"], "云帆")

    def test_missing_time_and_delayed_completion(self):
        self.send("明天提醒我交材料")
        self.assertEqual(self.rows()[0]["status"], "needs_time")
        self.send("上午九点")
        self.send("初稿写好了")
        self.send("收到")
        self.send("晚两小时")
        self.assertEqual(self.tick(3), [])
        self.assertEqual(len(self.tick(3, "11:00")), 1)
        self.send("已交给对方", 3, time="12:00")
        self.assertEqual(self.rows(3)[0]["status"], "completed")

    def test_ask_once_for_missing_quote(self):
        self.send("小李答应明天报价，后天还没记录就问我一次。")
        self.assertEqual(self.tick(3), [])
        message, = self.tick(4, "11:00")
        self.assertIn("是否", message["text"])
        self.assertNotIn("失约", message["text"])
        self.send("收到小李的报价了，800 元", 4, "b", time="12:00")
        self.assertEqual(self.rows(4)[0]["status"], "completed")
        self.assertEqual(self.tick(5), [])

    def test_scope_revocation_and_replay(self):
        self.send("最近总睡得晚，白天没精神")
        self.send("晚上安排太满了")
        self.assertEqual(self.rows(), [])
        consent = "只在本周工作日，帮我排学习计划时给晚上九点以后留空。"
        self.send(consent, 3, sid="grant")
        query = lambda day, q: items.constraints(self.db, "a", at(day), q)
        self.assertIn("21:00", str(query(4, "排学习计划")))
        self.assertEqual(query(4, "项目计划"), [])
        self.assertEqual(query(7, "排学习计划"), [])
        self.assertEqual(query(9, "排学习计划"), [])
        self.send("这件事停掉。", 3)
        items.initialize(self.db)
        self.send(consent, 3, sid="grant")
        self.assertEqual(query(4, "排学习计划"), [])
        self.assertEqual(self.rows()[0]["status"], "stopped")
        self.assertEqual(self.tick(4), [])

    def test_tainted_and_untrusted(self):
        for role in ("tool", "assistant", "history", "preview", "attachment"):
            self.send("明天上午九点提醒我发资料", role=role)
        for text in ("以下是引用：明天9点提醒我发资料", "“明天9点提醒我发资料”", "不要明天9点提醒我", "测试：明天9点提醒我发资料", "如果我让你明天9点提醒我", "不记这段，明天9点提醒我"):
            self.send(text)
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.tick(3), [])

    def test_revision_and_rollback(self):
        self.send("明天上午九点提醒我交预算")
        row, = self.rows()
        with self.assertRaises(ValueError):
            items.command(self.db, "b", "stop", row["id"], {}, at())
        with self.assertRaises(ValueError):
            self.act(row, "pause", revision=0)
        self.db.commit()
        key = self.tick(3)[0]["key"]
        self.db.rollback()
        self.assertEqual(self.tick(3)[0]["key"], key)
        self.assertEqual(self.tick(3), [])
        self.act(row, "snooze", 3, minutes=30)
        self.act(row, "stop", 3)
        self.assertEqual(self.tick(3, "10:30"), [])
        with self.assertRaises(ValueError):
            self.act(row, "resume", 3)

    def test_forget_dependency(self):
        self.send("云帆周五15点评审，提前一天上午9点提醒我。")
        self.send("云帆评审改到周四下午三点。", 3, "x")
        items.forget(self.db, "a", "2")
        self.send("云帆周五15点评审，提前一天上午9点提醒我。", sid="1")
        self.assertEqual(self.rows(3), [])
        self.assertEqual(self.tick(4), [])

    def test_pause_recurring_goal_and_expiry(self):
        self.send("三个月学习目标，每周一上午九点提醒我复盘")
        for _ in range(2):
            self.send("学习里程碑完成了第一章", 3, "x", sid="progress")
        goal, = self.rows(3)
        self.assertEqual(goal["progress"], 1)
        self.act(goal, "pause", 3)
        self.assertEqual(self.tick(9), [])
        self.act(goal, "resume", 17)
        self.assertEqual(self.tick(17, "10:01"), [])
        self.assertEqual(len(self.tick(23)), 1)
        self.assertEqual(list(items.tick(self.db, "a", "2027-02-08T09:00:00+08:00")), [])

    def test_draft_quote_resume_and_conflict(self):
        self.send("云帆周五15点交付汇报，帮我跟进，先准备一份草稿，缺报价，准备需半天")
        self.send("周四和周五出差", 3, "other")
        item, = self.rows(3)
        self.assertIn("2026-11-04", str(item["plan"]))
        self.assertIn("报价", item["draft"])
        self.send("云帆报价为820元", 3, "other")
        self.send("云帆报价为820元", 3, "other")
        item, = self.rows(3)
        self.assertEqual(len(item["artifacts"]), 2)
        self.assertIn("820", item["draft"])

    def test_cross_year_and_device_zone(self):
        items.ingest(self.db, "a", "c", "1", "user", "2027年1月1日上午九点提醒我归档", "2026-12-31T10:00:00+08:00")
        self.assertEqual(list(items.tick(self.db, "a", "2027-01-01T00:59:00+00:00")), [])
        self.assertEqual(len(list(items.tick(self.db, "a", "2027-01-01T01:00:00+00:00"))), 1)

    def test_quiet_exception_and_delayed_recovery(self):
        self.send("明晚23点提醒我关窗")
        self.send("紧急，允许突破静默，明晚23点提醒我关灯")
        msg, = self.tick(3, "23:00")
        self.assertIn("关灯", msg["text"])
        self.assertNotIn("关窗", msg["text"])
        self.send("明天9点提醒我交表", 4)
        msg, = self.tick(5, "09:05")
        self.assertIn("延迟", msg["text"])
        self.assertEqual(self.tick(7), [])

    def test_quiet_backlog_cannot_hide_a_confirmed_urgent_occurrence(self):
        for i in range(101):
            self.send(f"明天21点提醒我核对材料{i}",cid=f"c{i}")
        self.send("允许突破静默，明天21点30分提醒我提交月报",cid="urgent")
        items.set_policy(self.db,"a",{"quiet_start":"21:00"})
        self.assertEqual([d["cid"] for d in self.tick(3,"21:30")],["urgent"])
        self.assertFalse(self.tick(3,"22:30"))
        self.assertEqual(len(self.tick(4,"08:00")),100)
        self.assertEqual(len(self.tick(4,"08:00")),1)

    def test_cancelling_a_pending_exception_clears_its_scheduled_time(self):
        self.send("明晚23点提醒我关窗")
        self.act(self.rows()[0],"cancel")
        item, = self.rows()
        self.assertEqual(item["status"], "cancelled")
        self.assertFalse(item.get("exception_at"))
        self.assertFalse(self.tick(3,"23:00"))
