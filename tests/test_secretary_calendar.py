"""Cross-entry calendar checks. All data, accounts and delivery times are synthetic."""
import json
import unittest
from datetime import datetime, timedelta
from uuid import uuid4

from assistant import agenda, briefs, items, memory, progress, scheduling
from intelligence import _BINS
from weekly_report import summarize_topics
from assistant_support import Fixture
from security.memory_relay import recall_for_turn


class CalendarContract(unittest.TestCase):
    def test_calendar_matrix(self):
        # Independent calendar anchors (the reference, next Monday, three days later).
        anchors = (
            ("2026-11-02", "2026-11-09", "2026-11-05"),
            ("2026-12-30", "2027-01-04", "2027-01-02"),
            ("2027-01-02", "2027-01-04", "2027-01-05"),
            ("2027-01-03", "2027-01-04", "2027-01-06"),
            ("2028-02-26", "2028-02-28", "2028-02-29"),
            ("2028-02-29", "2028-03-06", "2028-03-03"),
            ("2028-12-31", "2029-01-01", "2029-01-03"),
        )
        cases = set()
        errors = []
        for ref, monday, third in anchors:
            now = datetime.fromisoformat(ref + "T10:00:00+08:00")
            first = datetime.fromisoformat(monday)
            phrases = [("大后天", third)]
            for prefix, offset in (("下周", 0), ("下星期", 0), ("下个星期", 0), ("下周星期", 0),
                                   ("下下周", 7), ("下下星期", 7), ("下下个星期", 7)):
                for index, weekday in enumerate("一二三四五六日"):
                    phrases.append((prefix + weekday, (first + timedelta(days=offset + index)).date().isoformat()))
            for phrase, expected in phrases:
                cases.add((ref, phrase))
                _, trigger, _, _ = scheduling.timing(phrase + "下午三点半提醒我交材料", now)
                if trigger is None or trigger.isoformat() != expected + "T15:30:00+08:00":
                    errors.append((ref, phrase, expected, trigger))
        self.assertEqual(len(cases), 350)
        self.assertEqual(len(errors), 0, errors[:4])

    def test_absolute_and_relative_days(self):
        now = datetime.fromisoformat("2027-01-02T10:00:00+08:00")
        for day, expected in (("1月6日周三", "01-06"), ("2027年1月6日（星期三）", "01-06"),
                              ("明天周日", "01-03"), ("下月三号", "02-03"), ("下个月3日", "02-03"),
                              ("大后天", "01-05"), ("下下周日", "01-17")):
            with self.subTest(day=day):
                self.assertEqual(scheduling.day_of(day, now).strftime("%m-%d"), expected)
        for phrase in ("1月6日周四", "1月6日和1月7日", "周二或周四", "下下下周一", "明天周一",
                       "下月31日", "2027年2月29日", "昨天周三", "下周三或周六"):
            with self.subTest(phrase=phrase):
                with self.assertRaises(ValueError):
                    scheduling.timing(phrase + "上午九点提醒我取件", now)


class SecretaryFlow(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.close)
        self.at("01-02", "10:00")
        self.bind()

    def bind(self):
        child = self.f.child("问答")
        with self.f.store.tx(True) as db:
            db.execute("CREATE TABLE hermes_bindings(account,conversation_id,logical_id)")
            db.execute("INSERT INTO hermes_bindings VALUES('a',?,'bound')", (child,))

    def at(self, day, clock):
        self.f.set_time(f"2027-{day}T{clock}:00+08:00")

    def say(self, msg, thread="工作"):
        if thread == "main":
            with self.f.store.tx(True) as db:
                main = self.f.store.main(db, "a")
            self.f.engine.submit("a", uuid4().hex, main, msg, timezone="Asia/Shanghai")
        else:
            self.f.send(thread, msg)
        self.f.drain()
        self.assertFalse(self.f.state()["failed_inputs"])
        return self.f.state()["items"]

    def ask(self, q):
        r = recall_for_turn(self.f.store.path, "a", "bound", q, now=self.f.now.isoformat())
        return json.loads(r[r.index("{"):]) if r else {}

    def test_receipts_and_real_delivery_rows(self):
        for entry, text, due in (("main", "大后天上午九点提醒我提交材料", "01-05T09:00"),
                                 ("工作", "下下周三下午三点提醒我发邀请", "01-13T15:00")):
            rows = self.say(text, entry)
            row, = [r for r in rows if r["remind_at"] == "2027-" + due + ":00+08:00"]
            with self.f.store.tx() as db:
                receipt, = items.receipts(db, "a", row["cid"], text, self.f.now)
                self.assertEqual(receipt["提醒"], row["remind_at"])
                label = "2027年01月05日 星期二 09:00" if entry == "main" else "2027年01月13日 星期三 15:00"
                self.assertEqual(receipt["提醒北京时间"], label)
        self.f.restart()
        for day, tm, count in (("01-04", "09:00", 0), ("01-05", "09:00", 1),
                               ("01-06", "15:00", 1), ("01-13", "15:00", 2)):
            self.at(day, tm)
            self.f.drain()
            self.f.drain()
            self.assertEqual(len(self.f.deliveries()), count)

    def test_conflicts_must_not_grant_an_alarm(self):
        for i, day in enumerate(("1月6日周四", "下下下周三", "明天周一", "下周三或周五")):
            self.say(day + "下午三点提醒我提交材料", "main" if i % 2 else str(i))
        self.assertFalse(self.f.active_triggers())
        self.assertTrue(all(x["status"] == "needs_time" for x in self.f.state()["items"]))

    def test_two_extended_dates_in_one_main_request(self):
        msg = "大后天上午九点提醒我取书。另外下下周三下午三点提醒我交材料。"
        self.say(msg, "main")
        self.assertEqual(self.f.active_triggers(), ["2027-01-05T09:00:00+08:00", "2027-01-13T15:00:00+08:00"])
        self.f.restart()
        self.at("01-05", "09:00")
        self.f.drain()
        self.assertEqual(len(self.f.deliveries()), 1)
        self.at("01-13", "15:00")
        self.f.drain()
        self.f.drain()
        self.assertEqual(len(self.f.deliveries()), 2)

    def test_split_reminders_never_authorize_a_quoted_command(self):
        for lead in ("小杰说他会帮我", "解释一下", "不要", "举例", "这是示例"):
            self.say(lead + "大后天上午九点提醒我取书。另外下下周三下午三点提醒我交材料。", "main")
        self.assertFalse(self.f.active_triggers())

    def test_controls_reuse_the_booked_day(self):
        self.say("大后天上午九点提醒我拿包裹。")
        self.say("下月三号上午九点提醒我拿包裹。")
        self.assertEqual(len(self.f.active_triggers()), 2)
        self.say("取消下下下周三上午九点的拿包裹提醒")
        self.assertEqual(len(self.f.active_triggers()), 2)
        self.say("取消下月三号上午九点的拿包裹提醒")
        self.assertEqual(self.f.active_triggers(), ["2027-01-05T09:00:00+08:00"])
        self.say("取消大后天上午九点的提醒")
        self.assertEqual(self.f.active_triggers(), [])
        self.assertFalse(agenda.requested("下下下周四有哪些安排？"))

    def test_meeting_edit_with_corroborating_weekday(self):
        self.say("云杉项目下周三上午十点到十一点有客户会议，会前半小时提醒我，会后十分钟提醒我发纪要。")
        self.say("云杉项目的客户会议改到1月14日周四下午两点。", "修改")
        self.assertEqual(self.f.active_triggers(), ["2027-01-14T13:30:00+08:00", "2027-01-14T15:10:00+08:00"])

    def test_meeting_both_alarms_follow_new_day(self):
        self.say("云杉项目下周三上午十点到十一点有客户会议，会前半小时提醒我，会后十分钟提醒我发纪要。")
        self.say("云杉项目的客户会议改到下下周三下午三点。", "调整")
        expected = ["2027-01-13T14:30:00+08:00", "2027-01-13T16:10:00+08:00"]
        self.assertEqual(self.f.active_triggers(), expected)
        self.say("云杉项目的客户会议改到1月14日周五下午两点。", "再调")
        self.assertEqual(self.f.active_triggers(), expected)
        self.say("取消云杉项目的客户会议。", "取消")
        self.assertEqual(self.f.active_triggers(), [])

    def test_range_and_partial_days_use_only_matching_events(self):
        for n, when in enumerate(("1月3日上午九点", "1月3日下午三点", "1月4日上午九点",
                                  "1月5日下午两点", "1月6日下午三点", "1月7日上午九点")):
            self.say(when + "提醒我提交材料", str(n))
        for query, dates in (("下周一到周三有哪些安排？", [4, 5, 6]),
                             ("下周一至周三有哪些安排？", [4, 5, 6]),
                             ("下周一到下周三有哪些安排？", [4, 5, 6]),
                             ("下周一和周三有哪些安排？", [4, 6]),
                             ("下周一、周三各有哪些安排？", [4, 6]),
                             ("1月4日到1月6日有哪些安排？", [4, 5, 6]),
                             ("未来三天有哪些安排？", [3, 3, 4]),
                             ("明天上午有哪些安排？", [3]),
                             ("这个周末有哪些安排？", [3, 3])):
            with self.subTest(query=query):
                self.assertTrue(agenda.requested(query))
                found = self.ask(query)["已登记安排"]
                self.assertEqual([int(x["时间"][3:5]) for x in found], dates)
        self.assertIn("09:00", self.ask("明天上午有哪些安排？")["已登记安排"][0]["时间"])
        self.assertEqual(len(self.f.active_triggers()), 6)
        for q in ("明天上午小陈有什么安排？", "帮我转述下周一到周三有什么安排？",
                  "下周三或周五有哪些安排？", "未来三天杭州有哪些会议？"):
            self.assertNotIn("已登记安排", self.ask(q))

    def test_week_has_a_visible_count_past_preview(self):
        for day in range(4, 11):
            self.say(f"1月{day}日上午九点提醒我交材料", str(day))
        r = self.ask("下周日程有哪些？")
        self.assertEqual(len(r["已登记安排"]), 5)
        self.assertEqual(r["安排概况"], {"匹配": 7, "已列": 5, "还有": 2})

    def test_latest_project_progress_replaces_obsolete_status(self):
        for n, text in enumerate(("云杉项目的方案我已经提交了。", "云杉项目的方案被退回了，尚未完成。",
                                  "云杉项目的方案我已经修改并重新提交了。", "云杉项目的合同尚未完成。",
                                  "白桦项目的方案尚未完成。")):
            self.at("01-02", f"10:0{n}")
            self.say(text, str(n))
        self.f.restart()
        with self.f.store.tx() as db:
            result = briefs.generate(db, "a", "week", self.f.now)
        self.assertIn("重新提交", result["text"])
        self.assertNotIn("方案被退回了，尚未完成", result["text"])
        self.assertNotIn("方案我已经提交了", result["text"])
        self.assertIn("云杉项目的合同尚未完成", result["text"])
        self.assertIn("白桦项目的方案尚未完成", result["text"])

    def test_topics_and_briefs_only_merge_unambiguous_changes(self):
        texts = ("我已经提交了云杉项目的方案。", "云杉项目的方案被退回了，尚未完成。",
                 "我已经重新提交了云杉项目的方案。")
        rows = [dict(group=_BINS[0], cid=str(i), ref=i, text=m, role="用户", topic="会话" + str(i))
                for i, m in enumerate(texts, 1)]
        topic, = summarize_topics(rows)
        self.assertEqual(topic["title"], "云杉项目")
        self.assertIn("退回后已重新提交", topic["outcome"])
        self.assertNotIn("待办", topic["outcome"])
        self.assertIn("尚未确认审核结果", topic["outcome"])
        self.assertEqual(topic["refs"], [1, 2, 3])
        stages = list(progress.consolidate(enumerate(texts[:2])))
        self.assertEqual(stages[0][2], "待办")
        stages = list(progress.consolidate(enumerate((*texts, "云杉项目的方案已经通过审核。"))))
        self.assertEqual(stages[0][2], "已完成")
        self.assertIn("通过审核", stages[0][1])
        for other in ("云杉项目的合同已经提交了。", "白桦项目的方案已经提交了。",
                      "云杉项目的方案已经提交了吗？", "云杉项目的方案已经提交了，合同尚未完成。",
                      "听说云杉项目的方案已经提交了。", "云杉项目的方案还没有提交。"):
            self.assertFalse(list(progress.consolidate(enumerate((texts[1], other)))), other)

    def test_confirmation_and_evidence_remain_independent(self):
        entries = ("云杉项目的方案我已经提交了。", "云杉项目的方案被退回了，尚未完成。",
                   "云杉项目的方案我已经重新提交了。")
        for i, msg in enumerate(entries):
            self.at("01-02", f"10:0{i}")
            self.say(msg, str(i))
        with self.f.store.tx(True) as db:
            history = briefs.generate(db, "a", "week", self.f.now)
            self.assertEqual(len(history["sources"]), 3)
            self.assertNotIn("待办", history["text"])
            memory.command(db, "a", "disable_source", self.f.child("2"), {}, self.f.now)
            current = briefs.generate(db, "a", "week", self.f.now)
        self.assertNotIn("重新提交", current["text"])
        self.assertIn("待办", current["text"])
        self.assertEqual(len(current["sources"]), 2)

    def test_attendance_time_and_deduplication(self):
        self.at("01-05", "19:00")
        for i, time in enumerate(("我今天上午九点", "我今天下午四点", "我今天16点", "今天上午九点我", "我今天09:00")):
            self.say(time + "参加了云杉项目的评审会。", str(i))
        self.say("我同事今天上午十点参加了云杉项目的评审会。", "旁人")
        self.say("我今天下午五点原计划参加云杉项目的评审会，但取消了。", "取消")
        r = self.ask("我这周参加了几次云杉项目的评审会？")
        self.assertEqual(len(r["证据"]), 2)
        self.assertEqual(r["可核实参会场次"], 2)

    def test_large_attendance_set_and_disabled_chat(self):
        self.at("04-28", "20:00")
        with self.f.store.tx(True) as db:
            for day in range(70):
                date = self.f.now - timedelta(days=day)
                cid = self.f.children["问答"] if day < 3 else f"other-{day}"
                for account in ("a", "b"):
                    memory.ingest(db, account, cid, f"s{day}", "user",
                                  "我今天下午四点参加了云杉项目的评审会。", date.isoformat())
            memory.ingest(db, "a", "previous", "old", "user", "我今天参加了云杉项目的评审会。",
                          "2026-12-31T15:00:00+08:00")
            q = "我今年一共参加了多少场云杉项目的评审会？"
            self.assertEqual(memory.recall(db, "a", q.replace("今年", "去年"), self.f.now)[0]["source_id"], "old")
            self.assertEqual(memory.recall(db, "a", q.replace("今年", "2026年"), self.f.now)[0]["verified_attendance"], 1)
            data = memory.recall(db, "a", q, self.f.now, limit=2)
            self.assertEqual(len(data), 2)
            self.assertEqual(data[0]["verified_attendance"], 70)
            memory.command(db, "a", "disable_source", self.f.children["问答"], {}, self.f.now)
            self.assertEqual(memory.recall(db, "a", q, self.f.now)[0]["verified_attendance"], 67)
            self.assertEqual(memory.recall(db, "b", q, self.f.now)[0]["verified_attendance"], 70)

    def test_attendance_budget_is_scoped_and_never_becomes_a_count(self):
        self.at("12-25", "19:00")
        with self.f.store.tx(True) as db:
            q = "我今年参加了几次云杉项目的评审会？"
            for i in range(257):
                date = (self.f.now - timedelta(days=i)).isoformat()
                memory.ingest(db, "a", "work", f"m{i}", "user", "我今天参加了云杉项目的评审会。", date)
            evidence = memory.recall(db, "a", q, self.f.now, limit=2)
            self.assertTrue(evidence)
            self.assertNotIn("verified_attendance", evidence[0])
            memory.ingest(db, "a", "unique", "other", "user", "我今天参加了白桦项目的评审会。",
                          self.f.now.isoformat())
            for i in range(257):
                memory.ingest(db, "a", "noise", f"n{i}", "user", f"白桦项目的产品手册更新到第{i+1}版。",
                              self.f.now.isoformat())
            notes = db.execute("SELECT count(*) FROM pa_mem_terms WHERE term='project:白桦'").fetchone()[0]
            self.assertGreater(notes, 256)
            rows = memory.recall(db, "a", q.replace("云杉", "白桦"), self.f.now, limit=1)
            self.assertEqual((rows[0]["source_id"], rows[0]["verified_attendance"]), ("other", 1))

    def test_plural_event_cannot_be_counted_as_one(self):
        self.say("我今天参加了两场云杉项目的评审会。")
        self.assertNotIn("可核实参会场次", self.ask("我这周参加了几次云杉项目的评审会？"))

    def test_no_unverified_count_for_undated_or_ambiguous_evidence(self):
        for msg in ("我参加了云杉项目的评审会。", "我今天参加了云杉项目的评审会和复盘会。"):
            self.say(msg)
        self.assertNotIn("可核实参会场次", self.ask("我参加过多少次云杉项目的会议？"))

    def test_attendance_count_is_independent_of_the_preview(self):
        for day in range(4, 11):
            self.at(f"01-{day:02}", "19:00")
            self.say("我今天参加了云杉项目的评审会。", str(day))
        r = self.ask("我这周参加了几次云杉项目的评审会？")
        self.assertLessEqual(len(r["证据"]), 6)
        self.assertEqual(r["可核实参会场次"], 7)
        self.assertNotIn("可核实参会场次", self.ask("我这周参加了几次白桦项目的评审会？"))
