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

    def test_proactive_price_comparison_never_uses_suffixes_or_other_scopes(self):
        self.put("budget", "请记住换机预算上限为6,000元")
        self.put("grant", "帮我关注换机报价")
        for index, text in enumerate((
                "新电脑报价5,39元", "新电脑报价为6000元到6500元", "新电脑报价可能是7000元",
                "云桥项目采购电脑报价4000元", "新电脑报价6700美元", "新电脑报价5200.501元",
                "新电脑报价原价5600元，促销价5000元", "电脑报价待定，定金500元",
        )):
            self.put(f"unclear{index}", text)
            self.assertNotIn("可选下一步", self.brief()["text"], text)
        self.put("price", "新电脑报价5,390元")
        self.assertIn("低于预算 610 元", self.brief()["text"])
        self.put("quote", "新电脑报价5200.50元")
        self.put("irrelevant", "项目报价是2000元")
        self.assertIn("低于预算 799.50 元", self.brief()["text"])
        self.put("update", "换机预算上限改成5200.25元")
        self.assertIn("高于预算 0.25 元", self.brief()["text"])
        self.assertCountEqual(self.brief()["sources"], ["quote", "update", "grant"])
        memory.invalidate(self.db, "a", "update")
        memory.rebuild(self.db, "a")
        self.assertNotIn("可选下一步", self.brief()["text"])

    def test_corrected_prices_and_grants_keep_separate_authority(self):
        self.put("budget", "请记住换机预算上限为6000元")
        self.put("grant", "帮我关注换机报价")
        self.put("quote", "新电脑报价5000元")
        self.assertIn("低于预算 1000 元", self.brief()["text"])

        def correct(source, value):
            fact = next(f for f in memory.listing(self.db, "a", NOW) if f["source_id"] == source)
            memory.command(self.db, "a", "correct", fact["id"],
                           {"revision": fact["revision"], "text": value}, NOW)

        correct("quote", "新电脑报价5050元")
        self.assertIn("低于预算 950 元", self.brief()["text"])
        correct("budget", "换机预算上限7500元")
        self.assertIn("低于预算 2450 元", self.brief()["text"])
        self.assertNotIn("5000", self.brief()["text"])
        self.assertCountEqual(self.brief()["sources"], ["grant", "budget", "quote"])
        # A price correction cannot repair missing evidence, or grant permission.
        self.db.execute("UPDATE records SET conversation_id='other' WHERE id='quote'")
        self.assertNotIn("可选下一步", self.brief()["text"])
        self.db.execute("UPDATE records SET conversation_id='c' WHERE id='quote'")
        self.put("stop", "我已放弃换机")
        self.assertNotIn("可选下一步", self.brief()["text"])

    def test_retired_quote_does_not_expose_an_older_offer(self):
        self.put("budget", "请记住换机预算上限为6000元")
        self.put("grant", "帮我关注换机报价")
        self.put("old", "新电脑报价5000元", "2027-01-02T16:00:00+08:00")
        self.put("new", "新电脑报价5300元")
        # Simulate a retained but originally unversioned price.
        self.db.execute("UPDATE pa_mem_facts SET slot='',valid_to=NULL WHERE source_id IN ('old','new')")
        memory.rebuild(self.db, "a")
        self.assertIn("低于预算 700 元", self.brief()["text"])
        memory.invalidate(self.db, "a", "new")
        self.put("backfill", "新电脑报价4800元", "2027-01-02T19:00:00+08:00")
        memory.rebuild(self.db, "a")
        self.assertNotIn("可选下一步", self.brief()["text"])
        self.put("later", "新电脑报价5500元", "2027-01-03T18:30:00+08:00")
        self.assertNotIn("可选下一步", self.brief()["text"])
        self.assertIn("低于预算 500 元", self.brief(now="2027-01-03T19:00:00+08:00")["text"])

    def test_report_uses_only_the_verified_clause_without_the_follow_up_question(self):
        self.put("finished", "我已经交付了海星项目的计划书。你能帮我检查一下吗？")
        self.put("second", "我已提交飞鱼项目的计划书。你有什么建议吗？")
        self.put("synthetic", "我已经完成了结算。仅回复收到。")
        report = self.brief()
        self.assertCountEqual(report["sources"], ["finished", "second"])
        self.assertIn("已完成", report["text"])
        for denied in ("检查一下", "什么建议", "结算", "收到"):
            self.assertNotIn(denied, report["text"])
        self.assertFalse(items.listing(self.db, "a", NOW))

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
