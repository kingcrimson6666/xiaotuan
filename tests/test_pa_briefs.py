import sqlite3
import unittest

from assistant import briefs, items, memory
from store import SCHEMA


NOW = "2027-01-03T18:00:00+08:00"


class Briefs(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)
        self.db.executemany("INSERT INTO conversations(account,id,kind,main_id,title,updated_at) "
                            "VALUES(?,'c','main','c','主会话',?)", [("a", NOW), ("b", NOW)])
        memory.initialize(self.db)
        items.initialize(self.db)

    def put(self, sid, text, at=NOW, role="user", kind="message", account="a"):
        self.db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (account, sid, "c", sid, None, role, text, at, 1, kind))
        if kind in ("message", "result", "history"):
            memory.ingest(self.db, account, "c", sid, role, text, at)
            items.ingest(self.db, account, "c", sid, role, text, at)

    def brief(self, period="week", now=NOW):
        return briefs.generate(self.db, "a", period, now)

    def test_intervals_cross_year_and_future_excluded(self):
        self.put("1", "完成了旧版发布", "2026-12-27T15:59:59Z")
        self.put("2", "完成了周一发布", "2026-12-27T16:00:00Z")
        self.put("3", "完成了新版发布", "2027-01-01T00:00:00+08:00")
        self.put("4", "完成了晚间部署", "2027-01-03T18:01:00+08:00")
        self.put("5", "完成了其他账号的发布", account="b")
        self.assertCountEqual(self.brief()["sources"], ["2", "3"])
        for period in ("month", "quarter", "year"):
            self.assertEqual(self.brief(period)["sources"], ["3"])
        self.assertEqual(self.brief("day")["sources"], [])
        with self.assertRaises(ValueError):
            self.brief("abc")

    def test_drafts_failures_and_real_outputs_only(self):
        self.put("1", "我已经完成了采购验收")
        self.put("2", "帮我准备星空汇报草稿，缺报价")
        self.put("3", "小武答应明天报价，后天还没记录就问我一次")
        self.put("4", "明天上午九点提醒我交报告")
        self.put("5", "图纸提交失败，等待重试")
        self.put("6", "联调编号12345678，只回复收到")
        self.put("7", "已完成口令更换 abc123")
        self.put("8", "预算明细\n" + "说明\n" * 800 + "交通 210 元\n酒店 150 元\n总计 360 元",
                 role="assistant", kind="result")
        first = self.brief()
        self.put("9", first["text"], role="assistant", kind="summary")
        self.assertEqual(self.brief(), first)
        self.assertCountEqual(first["sources"], ["1", "2", "3", "4", "5", "8"])
        for expected in ("完成", "草稿", "未发送", "等待", "待办", "失败", "360"):
            self.assertIn(expected, first["text"])
        for denied in ("abc123", "12345678", "只回复", "口令"):
            self.assertNotIn(denied, first["text"])

    def test_forget_invalidates_and_disabled_record_never_used(self):
        self.put("1", "我已完成秋霜部署")
        fact, = memory.listing(self.db, "a", NOW)
        memory.command(self.db, "a", "forget", fact["id"], {}, NOW)
        self.assertEqual(self.brief()["sources"], [])
        memory.command(self.db, "a", "disable_source", "c", {}, NOW)
        self.put("2", "我已完成另一项任务")
        self.assertEqual(self.brief()["sources"], [])

    def test_evening_uses_latest_deadline(self):
        self.put("1", "蓝星周五15点评审，提前一天上午9点提醒我。", "2026-11-02T08:00:00+08:00")
        am = self.brief("day", "2026-11-02T09:00:00+08:00")
        self.put("2", "蓝星评审提前到周四下午三点", "2026-11-02T11:00:00+08:00")
        pm = self.brief("evening", "2026-11-02T18:00:00+08:00")
        self.assertIn("2026-11-06", am["text"])
        self.assertIn("2026-11-05", pm["text"])
        self.assertNotIn("2026-11-06", pm["text"])
        self.assertCountEqual(pm["sources"], ["1", "2"])

    def test_comparison_needs_active_grant_and_user_supplied_quote(self):
        self.put("budget", "请记住换机预算上限为6000元", "2026-11-01T10:00:00+08:00")
        self.put("intent", "最近电脑内存不足，想换台电脑")
        self.put("price", "新电脑报价5200元")
        self.assertNotIn("低于预算", self.brief()["text"])
        self.put("grant", "帮我关注换机报价")
        report = self.brief()
        self.assertIn("低于预算 800 元", report["text"])
        self.assertNotIn("实时", report["text"])
        self.assertTrue({"budget", "price", "grant"}.issubset(report["sources"]))
        self.put("stop", "我已放弃换机")
        self.assertNotIn("低于预算", self.brief()["text"])

    def test_failure_status_without_user_echo_and_native_source(self):
        self.put("failure", "云帆地图上传失败，等待重试", role="assistant", kind="result")
        self.put("native", "已经完成络绎项目评审", kind="native_receipt")
        memory.ingest(self.db, "a", "c", "native", "user", "已经完成络绎项目评审", NOW)
        report = self.brief()
        self.assertIn("上传失败", report["text"])
        self.assertIn("络绎", report["text"])
        self.assertCountEqual(report["sources"], ["failure", "native"])

    def test_orphaned_item_must_not_leak_into_brief(self):
        self.put("budget", "我答应佳佳交松石预算")
        self.db.execute("DELETE FROM records WHERE account='a' AND id='budget'")
        report = self.brief()
        self.assertNotIn("松石", report["text"])
        self.assertEqual(report["sources"], [])

    def test_no_report_from_hidden_item_without_memory_fact(self):
        self.put("secret", "帮我准备研究汇报草稿")
        memory.command(self.db, "a", "disable_source", "c", {}, NOW)
        report = self.brief()
        self.assertNotIn("研究汇报", report["text"])
        self.assertEqual(report["sources"], [])
