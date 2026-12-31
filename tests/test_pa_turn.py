"""Agenda and acknowledgments are projections of the live ledger, never new grants."""
import json
import unittest
from uuid import uuid4

from assistant_support import Fixture
from assistant import briefs
from security.memory_relay import recall_for_turn


def at(day, hhmm):
    return f"2026-11-{day:02}T{hhmm}:00+08:00"


class TurnPlan(unittest.TestCase):
    def setUp(self):
        f = self.f = Fixture()
        self.addCleanup(f.close)
        f.set_time(at(2, "10:00"))
        dest = f.child("安排")
        with f.store.tx(True) as db:
            db.execute("CREATE TABLE hermes_bindings(account,conversation_id,logical_id)")
            db.execute("INSERT INTO hermes_bindings VALUES('a',?,'bound')", (dest,))

    def say(self, msg, thread="工作"):
        self.f.send(thread, msg)
        self.f.drain()
        self.assertFalse(self.f.state()["failed_inputs"])
        return self.f.state()["items"]

    def ask(self, msg, account="a", sid="bound"):
        reply = recall_for_turn(self.f.store.path, account, sid, msg, now=self.f.now.isoformat())
        return json.loads(reply[reply.index("{"):]) if reply else {}

    def report(self, period="day"):
        with self.f.store.tx() as db:
            return briefs.generate(db, "a", period, self.f.now)

    def test_agenda_moves_across_sessions_and_never_replays_cancelled_items(self):
        one, = self.say("云帆周五9点开会，提前半小时提醒我")
        self.say("云帆那场会议改到周四14点", "跟进")
        self.say("周四上午11点提醒我还书", "生活")
        self.say("周四晚上9点提醒我取衣服", "生活")
        self.say("取消取衣服的提醒", "生活")
        self.f.restart()
        self.f.set_time(at(5, "08:00"))
        plan = self.ask("我今天应该先做什么？")
        self.assertEqual(plan["证据"], [])
        rows = plan["已登记安排"]
        self.assertEqual(len(rows), 2)
        self.assertIn("还书", rows[0]["事项"])
        self.assertIn("云帆", rows[1]["事项"])
        self.assertIn("14:00", rows[1]["时间"])
        self.assertIn("13:30", rows[1]["时间"])
        self.assertNotIn("周五", str(rows))
        self.assertNotIn("取衣服", str(rows))
        self.assertFalse(self.ask("今天有什么安排？", "b"))
        self.assertFalse(self.ask("今天有什么安排？", sid="other"))
        self.f.cmd("pause", one["id"])
        self.assertNotIn("云帆", str(self.ask("今天还有哪些安排？")))
        self.f.cmd("resume", one["id"])
        self.f.cmd("disable_source", self.f.child("工作"))
        self.assertNotIn("云帆", str(self.ask("今天还有哪些安排？")))

    def test_question_about_schedule_writes_no_new_alerts(self):
        self.say("明天上午9点提醒我带雨伞")
        for query in ("明天提醒我做什么", "明天我有哪些待办？", "明天我还有什么安排"):
            before = self.f.state()["items"]
            self.assertIn("带雨伞", str(self.ask(query).get("已登记安排")))
            self.assertEqual(self.say(query, "安排"), before)
        self.assertNotIn("已登记安排", self.ask("帮我解释一下什么是时间管理"))
        self.assertNotIn("已登记安排", self.ask("天气如何？"))
        self.assertNotIn("已登记安排", self.ask("不要记住，明天我有什么安排"))
        self.assertEqual(self.ask("今天还有什么安排？")["已登记安排"], [])
        self.assertFalse(self.f.deliveries())

    def test_brief_at_start_of_day_surfaces_upcoming_work_once(self):
        self.say("明天上午9点提醒我交材料")
        self.say("明天上午10点提醒我带工牌", "出行")
        self.say("后天9点提醒我取书", "出行")
        self.f.set_time(at(2, "19:00"))
        evening = self.report("evening")
        self.assertIn("明天的安排", evening["text"])
        self.assertIn("带工牌", evening["text"])
        self.f.set_time(at(3, "08:00"))
        morning = self.report()
        self.assertIn("今天接下来", morning["text"])
        self.assertEqual(morning["text"].count("交材料"), 1)
        self.assertLess(morning["text"].find("交材料"), morning["text"].find("带工牌"))
        self.assertNotIn("取书", morning["text"])
        self.assertEqual(len(morning["sources"]), 2)
        self.assertFalse(self.f.deliveries())
        self.f.set_time(at(3, "09:00"))
        self.f.drain()
        self.assertEqual(len(self.f.deliveries()), 1)
        self.assertNotIn("交材料", str(self.ask("今天还有哪些待办？")["已登记安排"]))

    def test_suggested_time_is_labelled_and_uses_no_new_authority(self):
        self.say("云山周五15点交付汇报，帮我跟进，准备需要半天")
        self.say("周五上午10点开会", "会议")
        self.f.set_time(at(5, "08:00"))
        plan = self.ask("今天我先做什么比较好？")
        self.assertIn("建议准备", str(plan["已登记安排"]))
        self.assertIn("13:00", str(plan["已登记安排"]))
        self.assertNotIn("提醒", str(plan["已登记安排"]))
        self.assertFalse(self.f.deliveries())
        self.assertEqual(self.f.active_triggers(), [at(6, "15:00")])

    def test_receipt_follows_real_main_route(self):
        f = self.f
        query = "明天上午九点开会，提前半小时提醒我"
        f.engine.submit("a", uuid4().hex, f.store.open("a")["main_id"], query, timezone="Asia/Shanghai")
        f.drain()
        row, = f.state()["items"]
        with f.store.tx(True) as db:
            db.execute("INSERT INTO hermes_bindings VALUES('a',?,'routed')", (row["cid"],))
        found = self.ask(query, sid="routed").get("本次事项")
        self.assertTrue(found)
        self.assertEqual(found[0]["提醒"], at(3, "08:30"))
        self.assertNotIn("本次事项", self.ask(query))

    def test_two_queued_prompts_get_distinct_live_receipts_in_the_same_thread(self):
        first = "明天上午九点提醒我查门票"
        second = "后天上午十点提醒我寄快递"
        self.f.send("安排", first)
        self.f.send("安排", second)
        self.f.drain()
        self.assertEqual(self.ask(first)["本次事项"][0]["提醒"], at(3, "09:00"))
        self.assertEqual(self.ask(second)["本次事项"][0]["提醒"], at(4, "10:00"))
        self.assertNotIn("本次事项", self.ask("明天上午九点提醒我买门票"))
        self.f.set_time(at(2, "10:05"))
        self.assertNotIn("本次事项", self.ask(first))

    def test_forward_questions_never_use_retrospective_summary(self):
        import intelligence
        from unittest.mock import Mock
        model = Mock(side_effect=AssertionError("explicit plans are handled locally"))
        prompts = ("今天我应该先做什么？", "我今天应该先做什么", "明天我有哪些安排", "今天我先做什么比较好？",
                   "我这周还要做什么？", "列出我的待办", "今天我接下来要做什么")
        for q in prompts:
            for router in (None, model):
                with self.subTest(q=q):
                    self.assertEqual(intelligence.route(q, [], router), [{"action": "direct", "text": q}])
        model.assert_not_called()
        for q in ("这周我都做了什么？", "今天我完成了哪些任务？", "今天我都做了哪些事情？"):
            self.assertEqual(intelligence.route(q, [])[0]["action"], "summary")

    def test_no_agenda_in_ordinary_questions_quotes_or_third_party_schedules(self):
        self.say("明天上午9点提醒我看文档")
        for q in ("明天你能做什么？", "明天小王有什么安排？", "明天杭州有什么会议？",
                  "假设我明天有安排，应该做什么？", "今天安排任务有什么原则？",
                  "帮我翻译「明天我有哪些安排」", "今天有哪些在线任务管理软件？"):
            self.assertNotIn("已登记安排", self.ask(q), q)

    def test_weekday_questions_keep_the_prefix_and_distinguish_a_week_from_sunday(self):
        # A Wednesday with two weeks and two calendar years in the same fixture.
        self.f.set_time("2026-12-30T14:35:00+08:00")
        self.say("晨雾项目明天上午十点有例会。", "项目")
        self.say("冬雪项目明天下午三点有评审会。", "日程")
        self.say("冬雪项目的材料还没准备好。", "执行")
        self.say("冬雪项目的评审会挪到后天上午十点。", "变更")
        self.say("冬雪项目的评审会调整到下周一下午一点。", "再调整")
        self.say("晴空项目下周日早上九点有沟通会。", "会务")
        self.f.restart()
        for query, expected in (
            ("本周四有哪些会议？", ["12-31"]),
            ("这周五有什么安排？", []),
            ("下周一有哪些会议？", ["01-04"]),
            ("下星期一有哪些安排？", ["01-04"]),
            ("下个星期一我有会吗？", ["01-04"]),
            ("下周星期一有会吗？", ["01-04"]),
            ("下周日有哪些会议？", ["01-10"]),
            ("这周日有哪些会议？", []),
            ("下周日程有哪些？", ["01-04", "01-10"]),
            ("下星期有哪些会议？", ["01-04", "01-10"]),
            ("这周日程有哪些？", ["12-31"]),
        ):
            with self.subTest(query):
                events = self.ask(query)["已登记安排"]
                self.assertEqual([row["时间"][:5] for row in events], expected)
        self.assertFalse(self.f.active_triggers())
        self.say("取消冬雪项目的评审会。", "决定")
        self.f.restart()
        self.assertFalse(self.ask("下周一有哪些会议？")["已登记安排"])
        self.assertEqual(len(self.ask("下周日程有哪些？")["已登记安排"]), 1)
        self.assertFalse(any(r["status"] in {"pending", "active"} for r in self.f.state()["items"]))
        self.assertFalse(self.f.deliveries())

    def test_direct_meeting_questions_filter_out_tasks_and_third_party_queries(self):
        self.say("明天上午十点到十一点有会议。")
        self.say("明天下午三点提醒我取件。", "生活")
        for q in ("我这周二有会吗？", "明天有没有会议？", "明天要开会吗？", "本星期二有没有会？"):
            with self.subTest(q):
                event, = self.ask(q)["已登记安排"]
                self.assertIn("10:00", event["时间"])
        for q in ("明天老板有会吗？", "下周小林要开会吗？", "转述：明天有没有会议？", "如果这周二有会吗？"):
            self.assertNotIn("已登记安排", self.ask(q), q)
        self.assertEqual(self.f.active_triggers(), [at(3, "15:00")])

    def test_known_meeting_alone_never_grants_an_alert(self):
        self.say("明天上午10点到11点开会")
        self.say("明天下午两点提醒我买菜", "生活")
        rows = self.ask("我明天有哪些会议？")["已登记安排"]
        self.assertEqual(len(rows), 1)
        self.assertIn("会议", rows[0]["事项"])
        self.assertIn("10:00", rows[0]["时间"])
        self.assertNotIn("提醒", str(rows))
        self.assertEqual(self.f.active_triggers(), [at(3, "14:00")])
        self.say("取消明天上午10点到11点的会议")
        self.assertFalse(self.ask("我明天有哪些会议？")["已登记安排"])

    def test_in_progress_meetings_need_a_confirmed_end_and_live_sources(self):
        self.say("海风项目周五14点到15点开会。")
        self.say("竹林项目周五14点有会。", "另一个")
        self.say("周五16点到17点开会。", "之后")
        self.f.set_time(at(6, "14:15"))
        query = "我今天有哪些会议？"
        rows = self.ask(query)["已登记安排"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["时间"], "11-06 14:00–15:00 按计划进行中")
        self.assertIn("海风", rows[0]["事项"])
        self.assertIn("16:00", rows[1]["时间"])
        self.assertNotIn("竹林", str(rows))
        self.assertIn("按计划进行中", self.report()["text"])
        self.f.set_time(at(6, "15:00"))
        self.assertEqual(len(self.ask(query)["已登记安排"]), 1)
        self.assertNotIn("进行中", self.report()["text"])
        self.assertFalse(self.f.active_triggers())

    def test_rescheduled_meeting_in_progress_keeps_its_end_and_no_extra_alerts(self):
        self.say("海风项目周五10点到11点开会，提前20分钟提醒我，会后15分钟提醒我整理材料。")
        self.say("海风项目那场会议改到周五14点", "改期")
        self.f.restart()
        self.f.set_time(at(6, "14:15"))
        original = self.f.active_triggers()
        rows = self.ask("今天我有哪些会议？")["已登记安排"]
        self.assertEqual(len(rows), 1)
        self.assertIn("14:00–15:00", rows[0]["时间"])
        self.assertNotIn("整理材料", str(rows))
        self.assertIn("15:15", str(self.ask("今天有哪些安排？")["已登记安排"]))
        self.assertEqual(original, self.f.active_triggers())
        self.f.cmd("disable_source", self.f.child("改期"))
        self.f.restart()
        self.assertFalse(self.ask("今天我有哪些会议？")["已登记安排"])
        self.assertNotIn("14:00", self.report()["text"])
        self.assertFalse(self.f.active_triggers())

    def test_midnight_and_passive_edits_do_not_drop_confirmed_appointments(self):
        self.say("周五上午十点到十一点开会。")
        self.say("周五上午十点到十一点的会议改到周五14点到15点", "改期")
        self.say("周五晚上23点到次日凌晨1点开会", "夜班")
        self.f.set_time(at(6, "14:01"))
        self.assertIn("14:00–15:00", self.report()["text"])
        self.assertIn("跨日安排", self.report("evening")["text"])
        self.f.set_time(at(7, "00:30"))
        rows = self.ask("今天我有哪些会议？")["已登记安排"]
        self.assertEqual([e["时间"] for e in rows], ["11-06 23:00–11-07 01:00 按计划进行中"])
        self.f.set_time(at(7, "01:00"))
        self.assertFalse(self.ask("今天我有哪些会议？")["已登记安排"])
        self.assertFalse(self.f.active_triggers())

    def test_preparation_offer_never_hides_a_meeting_or_blocks_its_cancellation(self):
        self.say("青石项目周五上午九点有评审会。")
        card, = self.say("青石项目议程还没定。", "准备")
        self.assertEqual(card["status"], "pending")
        query = "周五我有哪些会议？"
        self.assertIn("09:00", str(self.ask(query)["已登记安排"]))
        self.say("取消明月项目周五上午九点的评审会。")
        self.assertIn("09:00", str(self.ask(query)["已登记安排"]))
        self.say("取消青石项目周五上午九点的评审会。")
        self.f.restart()
        self.assertFalse(self.ask(query)["已登记安排"])
        self.assertFalse(any(i["status"] == "pending" for i in self.f.state()["items"]))
        self.assertFalse(self.f.active_triggers())

    def test_meeting_list_separates_events_from_their_follow_up_alerts(self):
        self.say("明月项目周五下午2点到3点开会，会后15分钟提醒我整理纪要。")
        self.say("周五上午9点到10点开会，提前半小时提醒我，会后15分钟提醒我整理材料。", "筹备")
        events = self.ask("周五我有哪些会议？")["已登记安排"]
        self.assertEqual(len(events), 2)
        self.assertIn("09:00", events[0]["时间"])
        self.assertIn("14:00", events[1]["时间"])
        self.assertNotIn("整理", str(events))
        actions = self.ask("周五我有哪些安排？")["已登记安排"]
        self.assertEqual(len(actions), 4)
        self.assertIn("整理材料", actions[1]["事项"])
        self.assertIn("整理纪要", actions[-1]["事项"])
        self.assertEqual(self.f.active_triggers(), [at(6, t) for t in ("08:30", "10:15", "15:15")])

    def test_edit_and_original_are_both_revocable_dependencies(self):
        self.say("云帆周五9点开会，提前半小时提醒我")
        self.say("云帆那场会议改到周四14点", "改期")
        self.f.set_time(at(4, "18:00"))
        self.f.cmd("brief", "", {"period": "evening"})
        self.assertIn("14:00", self.f.state()["briefs"][0]["text"])
        self.f.cmd("disable_source", self.f.child("改期"))
        self.f.restart()
        self.assertFalse(self.f.state()["briefs"])
        self.assertFalse(self.ask("我明天有哪些会议？")["已登记安排"])
        self.assertNotIn("14:00", self.report("evening")["text"])
        self.assertFalse(self.f.active_triggers())

    def test_passive_meeting_move_preserves_source_revocation(self):
        self.say("周五9点开会")
        self.say("周五9点的会议改到周四14点", "改期")
        self.f.set_time(at(4, "18:00"))
        self.assertIn("14:00", self.report("evening")["text"])
        self.f.cmd("disable_source", self.f.child("工作"))
        self.assertFalse(self.ask("我明天有哪些会议？")["已登记安排"])
        self.assertNotIn("14:00", self.report("evening")["text"])

    def test_two_new_phrasings_keep_separate_triggers_on_split(self):
        f = self.f
        query = "明天上午9点开会，提前半小时提醒我。另外后天上午十点叫我查文件。"
        main = f.store.open("a")["main_id"]
        parts = f.engine.submit("a", "r", main, query)["dispatches"]
        f.drain()
        self.assertEqual(len(parts), 2)
        self.assertEqual(f.active_triggers(), [at(3, "08:30"), at(4, "10:00")])
        for msg in ("小杰说他会提醒我。另外明天9点通知我出门。", "解释下列句子，另外明天9点提醒我取书",
                    "这是示例，另外明天9点提醒我做事", "没让你提醒我，另外明天9点提醒我还书"):
            f.engine.submit("a", uuid4().hex, main, msg)
            f.drain()
            self.assertEqual(len(f.active_triggers()), 2)

    def test_distinct_project_roles_survive_the_turn_boundary_and_partial_revocation(self):
        self.say("朝露项目的负责人是小黄。", "负责人")
        self.say("朝露项目的联系人是小卓。", "联络")
        self.say("晚霞项目的经办人是小林。", "执行")
        self.say("晚霞项目的负责人是小唐。", "人事")
        self.f.restart()
        query = "小团，朝露项目的负责人和晚霞项目的经办人分别是谁？"
        answer = self.ask(query)
        self.assertCountEqual([f["分工"] for f in answer["证据"]], [
            {"项目": "朝露", "职责": "负责人", "姓名": "小黄"},
            {"项目": "晚霞", "职责": "经办人", "姓名": "小林"},
        ])
        self.f.cmd("disable_source", self.f.child("负责人"))
        self.f.restart()
        self.assertEqual([f["分工"]["姓名"] for f in self.ask(query)["证据"]], ["小林"])
        self.assertFalse(self.ask(query, "b"))
        self.assertFalse(self.f.active_triggers())

    def test_rollup_uses_the_reported_day_and_deduplicates_relative_dates(self):
        self.say("我今天参加了远山项目的评审会。", "甲")
        self.f.set_time(at(3, "09:00"))
        self.say("我昨天参加了远山项目的评审会。", "乙")
        self.say("我今天参加了远山项目的评审会。", "丙")
        self.say("同事今天参加了远山项目的评审会。", "其他")
        self.say("我昨天参加了远洋项目的评审会。", "别的项目")
        self.f.restart()
        query = "我这周一共参加了几次远山项目的评审会？"
        answer = self.ask(query)
        self.assertCountEqual([f["参会日期"] for f in answer["证据"]], ["2026-11-02", "2026-11-03"])
        self.f.cmd("disable_source", self.f.child("甲"))
        self.assertEqual(len(self.ask(query)["证据"]), 2)
        self.f.cmd("disable_source", self.f.child("乙"))
        self.assertEqual([f["参会日期"] for f in self.ask(query)["证据"]], ["2026-11-03"])
        self.assertFalse(self.f.active_triggers())
        self.assertFalse(self.f.deliveries())

    def test_passive_named_meeting_and_offer_move_together_without_grant(self):
        self.say("云山项目周四上午十点到十一点有客户会议。", "通知")
        offer, = self.say("云山项目的材料还没准备好。", "材料")
        self.say("云山项目的客户会议改到周五下午三点。", "改期")
        self.f.restart()
        current, = self.f.state()["items"]
        self.assertEqual((current["id"], current["status"], current["expires_at"]),
                         (offer["id"], "pending", at(6, "15:00")))
        self.assertEqual((current["scope"], current["remind_at"]), ([], None))
        self.assertFalse(self.ask("周四有哪些会议？")["已登记安排"])
        self.assertIn("15:00", str(self.ask("周五有哪些会议？")["已登记安排"]))
        self.f.set_time(at(6, "15:15"))
        self.f.drain()
        self.assertIn("15:00–16:00", str(self.ask("今天有哪些会议？")["已登记安排"]))
        self.assertFalse(self.f.deliveries())
        self.f.set_time(at(6, "16:00"))
        self.assertFalse(self.ask("今天有哪些会议？")["已登记安排"])

    def test_passive_named_cancel_uses_only_one_project_and_no_stale_offer(self):
        self.say("我周四上午十点要参加云山项目的客户会议。", "公司")
        self.say("远山项目周四上午十点也有客户会议。", "工作")
        pending, = self.say("云山项目的材料还没准备好。", "资料")
        self.assertEqual(pending["project"], "云山")
        self.say("云山项目的客户会议取消了。", "变更")
        self.say("云山项目的材料还没齐。", "提醒")
        self.f.restart()
        agenda, = self.ask("这周有哪些会议？")["已登记安排"]
        self.assertIn("远山", agenda["事项"])
        self.assertFalse(any(r["status"] in {"pending", "active"} for r in self.f.state()["items"]))
        self.assertFalse(self.f.active_triggers())
        self.assertFalse(self.f.deliveries())

    def test_passive_edits_are_ignored_when_ambiguous_negated_or_not_meetings(self):
        self.say("云杉项目周四上午十点有客户会议。", "客户")
        self.say("云杉项目周五上午八点有客户会议。", "规划")
        self.say("云杉项目的议程还没定。", "材料")
        initial = self.ask("这周有哪些会议？")
        self.assertEqual(len(initial["已登记安排"]), 2)
        revision = self.f.state()["items"][0]["revision"]
        for text in ("云杉项目的客户会议取消了。", "云杉项目的客户会议调整到周三上午八点。",
                     "云杉项目周四的会议没有取消。", "云杉项目周四的客户会议改到周三可以吗？",
                     "云杉项目周四的客户会议材料提交改到周三下午两点。",
                     "云杉项目周四上午十点的评审会取消了。", "不要把云杉项目的客户会议改到周六九点。"):
            self.say(text, "更改")
            self.assertEqual(self.ask("这周有哪些会议？"), initial, text)
            self.assertEqual(self.f.state()["items"][0]["revision"], revision, text)
        self.say("取消云杉项目周四上午十点的客户会议。", "更改")
        only, = self.ask("这周有哪些会议？")["已登记安排"]
        self.assertIn("11-06", only["时间"])
        self.assertEqual(self.f.state()["items"][0]["status"], "pending")
        self.assertFalse(self.f.deliveries())

    def test_preparation_done_after_move_and_revoking_either_source(self):
        for which in ("原约", "改期"):
            with self.subTest(revoke=which):
                name = "南风" if which == "原约" else "海风"
                self.say(f"{name}项目周四上午十点有评审会。", name+"原约")
                self.say(f"{name}项目的评审会改到周三下午四点。", name+"改期")
                self.say(f"{name}项目的资料还没准备好。", name+"材料")
                offer, = [r for r in self.f.state()["items"] if r["project"] == name]
                self.assertEqual(offer["expires_at"], at(4, "16:00"))
                self.f.cmd("disable_source", self.f.child(name+which))
                self.f.restart()
                self.say(f"{name}项目还缺文档。", name+"补充")
                self.assertNotIn(name, str(self.ask("这周有哪些会议？")["已登记安排"]))
                self.assertFalse(any(r["project"] == name for r in self.f.state()["items"]))
        self.say("秋水项目周四上午十点有客户会议。")
        self.say("秋水项目资料还没准备好。")
        self.say("秋水项目的资料准备好了。", "工作材料")
        self.assertEqual(self.f.state()["items"][0]["status"], "stopped")
        self.assertIn("秋水", str(self.ask("这周有哪些会议？")))
        self.assertFalse(self.f.deliveries())

    def test_meeting_before_after_shorthand_follows_only_the_matching_appointment(self):
        self.say("松涛项目周四上午十点到十一点有评审会，会前半小时提醒我，会后十分钟提醒我发纪要。")
        self.assertEqual(self.f.active_triggers(), [at(5, "09:30"), at(5, "11:10")])
        self.say("松涛项目的客户会议取消了。", "其他")
        self.assertEqual(self.f.active_triggers(), [at(5, "09:30"), at(5, "11:10")])
        self.say("松涛项目的评审会改到周五下午三点。", "新时间")
        self.f.restart()
        self.assertEqual(self.f.active_triggers(), [at(6, "14:30"), at(6, "16:10")])
        self.say("松涛项目的评审会取消了。", "更新")
        self.assertFalse(self.f.active_triggers())
        self.f.set_time(at(6, "17:00"))
        self.f.drain()
        self.assertFalse(self.f.deliveries())

    def test_meeting_edit_receipts_match_current_request_and_expire(self):
        original = "寒星项目周四上午十点有客户会议。"
        move = "寒星项目客户会议改到周五下午三点。"
        cancel = "寒星项目客户会议取消了。"
        self.say(original, "预约")
        self.say(move, "安排")
        self.f.restart()
        receipt, = self.ask(move)["本次事项"]
        self.assertIn("已改期", receipt["状态"])
        self.assertEqual(receipt["开会"], at(6, "15:00"))
        self.assertNotIn("本次事项", self.ask(cancel))
        self.assertFalse(self.ask(move, "b"))
        self.say(cancel, "安排")
        self.assertIn("已取消", self.ask(cancel)["本次事项"][0]["状态"])
        self.assertNotIn("15:00", str(self.ask(move)["本次事项"]))
        self.assertFalse(self.f.active_triggers())
        self.f.set_time(at(2, "10:05"))
        self.f.drain()
        self.assertNotIn("本次事项", self.ask(cancel))
        with self.f.store.tx() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM pa_meeting_ack").fetchone()[0], 0)

    def test_ambiguous_edits_request_clarification_without_an_alarm(self):
        self.say("雨杉项目周四上午十点有客户会议。")
        self.say("雨杉项目周五上午十点有客户会议。")
        query = "雨杉项目的客户会议改到周三下午三点。"
        self.say(query, "安排")
        status, = self.ask(query)["本次事项"]
        self.assertIn("原日期", status["状态"])
        self.assertNotIn("已改期", str(status))
        self.assertEqual(len(self.ask("这周有哪些会议？")["已登记安排"]), 2)
        self.assertFalse(self.f.active_triggers())

    def test_no_new_plan_from_reports_or_someone_elses_actions(self):
        for original in ("我上周五上午十点参加了青林项目的评审会。",
                         "同事周五上午十点要参加青林项目的客户会议。", "青林项目周五上午十点没有会议。",
                         "青林项目周五上午十点有会吗？", "青林项目周五下午三点开会的消息还没确认。"):
            self.say(original, "往事")
        self.say("青林项目的材料还没准备好。", "准备")
        self.assertFalse(self.ask("这周有哪些会议？")["已登记安排"])
        self.assertFalse(self.f.state()["items"])
        self.assertFalse(self.f.deliveries())

    def test_an_unrelated_update_does_not_clear_a_pending_offer(self):
        self.say("晨星项目周四上午十点有客户会议。", "安排")
        offer, = self.say("晨星项目材料还没齐。", "会务")
        for msg in ("晨星项目的材料还没准备好。", "晨星项目的材料准备好了就通知我。",
                    "晨星项目的材料准备好了吗？", "晨星项目同事说材料可能已经备齐了。"):
            self.say(msg, "核实")
            self.assertEqual([i["status"] for i in self.f.state()["items"] if i["id"] == offer["id"]], ["pending"])
        self.say("晨星项目的材料已经准备好了。", "核实")
        self.assertEqual([i["status"] for i in self.f.state()["items"] if i["id"] == offer["id"]], ["stopped"])
        self.assertFalse(self.f.deliveries())

    def test_tentative_or_multiple_targets_never_replace_a_reservation(self):
        self.say("青松项目周四上午十点到十一点有客户会议，会前半小时提醒我，会后十分钟提醒我发纪要。")
        baseline = self.ask("这周有哪些会议？")["已登记安排"]
        for phrase in ("没打算取消", "取消申请被驳回了", "通知取消了", "改到周五下午三点行不行",
                       "改到周五或周六上午十点", "改到周五上午十点到周六上午十一点",
                       "改到周五上午十点和周六上午十一点", "改到周四下午三点会不会更好",
                       "改到周四下午四点吧，先等等", "改到周五下午四点的消息不实"):
            msg = "青松项目客户会议" + phrase
            self.say(msg, "安排")
            self.assertEqual(self.ask("这周有哪些会议？")["已登记安排"], baseline, msg)
            self.assertEqual(self.f.active_triggers(), [at(5, "09:30"), at(5, "11:10")], msg)
        self.say("青松项目周四下午的客户会议取消了", "安排")
        self.assertEqual(self.ask("这周有哪些会议？")["已登记安排"], baseline)
        self.assertFalse(self.f.deliveries())

    def test_daily_meetings_do_not_depend_on_a_reminder(self):
        for kind in ("例会", "复盘会", "讨论会"):
            self.say(f"云海项目周三下午三点有{kind}。", kind)
        self.assertEqual(len(self.ask("周三有哪些会议？")["已登记安排"]), 3)
        self.say("云海项目的复盘会改期到周五下午三点。", "安排")
        self.say("云海项目的例会推迟至周四下午四点。", "安排")
        self.say("云海项目的讨论会取消了。", "安排")
        events = self.ask("这周有哪些会议？")["已登记安排"]
        self.assertEqual([e["时间"] for e in events], ["11-05 16:00 开始", "11-06 15:00 开始"])
        self.assertFalse(self.f.active_triggers())

    def test_rescheduled_notifications_are_delivered_once_after_restart(self):
        f = self.f
        self.say("彩云项目周四上午十点到十一点有评审会，会前半小时提醒我，会后十分钟提醒我发纪要。")
        update = "彩云项目的评审会推迟至周五下午三点。"
        rid = f.send("安排", update)
        f.drain()
        f.replay(rid)
        f.drain()
        f.restart()
        self.assertEqual(f.active_triggers(), [at(6, "14:30"), at(6, "16:10")])
        for point, count in ((at(5, "09:30"), 0), (at(5, "11:10"), 0),
                             (at(6, "14:29"), 0), (at(6, "14:30"), 1),
                             (at(6, "16:09"), 1), (at(6, "16:10"), 2)):
            f.set_time(point)
            f.drain()
            f.restart()
            f.drain()
            self.assertEqual(len(f.deliveries()), count, point)

    def test_uncertain_or_completed_reports_do_not_signal_upcoming_work(self):
        for text in ("同事小李周三下午三点要参加青松项目的评审会", "我还没决定要不要周三下午三点参加青松项目的评审会",
                     "周三下午三点的青松项目评审会已经开过了", "青松项目周五早上九点可能有客户会议",
                     "青松项目周四上午九点的复盘会还没确定", "同事周五上午十点有青松项目的例会"):
            self.say(text, "工作")
        self.say("青松项目的材料还没准备好。", "跟进")
        self.assertFalse(self.ask("这周有哪些会议？")["已登记安排"])
        self.assertFalse(self.f.state()["items"])
        self.assertFalse(self.f.active_triggers())

    def test_main_routes_cross_thread_lookups_without_choosing_one_source(self):
        from deploy.turn_overlay import wire_copy
        from security.inference_guard import check_input
        from security.risk import Risk

        self.say("朝露项目的负责人是小黄。", "甲")
        self.say("朝露项目的联系人是小卓。", "乙")
        self.say("晚霞项目的经办人是小林。", "丙")
        self.say("晚霞项目的负责人是小唐。", "丁")
        f = self.f
        query = "小团，朝露项目的负责人和晚霞项目的经办人分别是谁？"
        dispatch, = f.engine.submit("a", uuid4().hex, f.store.open("a")["main_id"], query)["dispatches"]
        f.drain()
        self.assertEqual((dispatch["action"], dispatch["status"]), ("direct", "queued"))
        with f.store.tx(True) as db:
            db.execute("INSERT INTO hermes_bindings VALUES('a',?,'lookups')", (dispatch["target_id"],))
        context = recall_for_turn(f.store.path, "a", "lookups", query, now=f.now.isoformat())
        data = json.loads(context[context.index("{"):])
        self.assertCountEqual([r["分工"]["姓名"] for r in data["证据"]], ["小黄", "小林"])
        message = {"role": "user", "content": query}
        wire_copy(message, context, lambda text, _: text)
        self.assertIn(context, message["content"])
        check_input(Risk(), json.dumps({"messages": [message]}, ensure_ascii=False).encode())
        self.assertFalse(self.ask(query, "b", "lookups"))
        self.assertFalse(f.active_triggers())

    def test_recall_queries_require_neither_a_routing_model_nor_a_session_guess(self):
        from intelligence import route

        calls = []

        def router(text, candidates):
            calls.append(text)
            return {"parts": [{"action": "new", "text": text, "title": "工作"}]}

        for query in ("小团，朝露项目的负责人和晚霞项目的经办人分别是谁？",
                      "云杉项目和白桦项目的负责人都是谁？", "朝露项目的负责人和对接人分别是谁？",
                      "小团，帮忙看看云杉项目由谁负责，谁来对接？",
                      "我上周参加了几次朝露项目的评审会？", "我这周一共参加了几次客户会议？"):
            self.assertEqual(route(query, [], model=router), [{"action": "direct", "text": query}])
        self.assertFalse(calls)
        for instruction in ("帮我写一封邮件，说明朝露项目和晚霞项目各由谁负责",
                            "把朝露项目的负责人和联系人改成小何", "继续修改朝露项目的负责人和联系人名单",
                            "翻译「朝露项目的负责人和联系人分别是谁？」",
                            "上周我参加了几次客户会议，明天提醒我发纪要。"):
            route(instruction, [], model=router)
            self.assertEqual(calls[-1], instruction)
        request = "新开一个会话查朝露项目的负责人和联系人分别是谁？"
        self.assertEqual(route(request, [], model=router)[0]["action"], "new")

    def test_main_meeting_receipt_is_current_and_drops_previous_dates(self):
        f = self.f
        main = f.store.open("a")["main_id"]
        self.say("云海项目周四上午十点到十一点有客户会议，会前半小时提醒我，会后十分钟提醒我发纪要。")
        for index, (query, expected) in enumerate((("云海项目的客户会议改到周五下午三点。", "已改期"),
                                                   ("云海项目的客户会议取消了。", "已取消"))):
            dispatch, = f.engine.submit("a", uuid4().hex, main, query)["dispatches"]
            f.drain()
            self.assertEqual(dispatch["status"], "queued")
            sid = "meeting" + str(index)
            with f.store.tx(True) as db:
                db.execute("INSERT INTO hermes_bindings VALUES('a',?,?)", (dispatch["target_id"], sid))
            receipt = self.ask(query, sid=sid)
            self.assertIn(expected, receipt["本次事项"][0]["状态"])
            self.assertNotIn("周四", str(receipt))
            self.assertNotIn("2026-11-05", str(receipt))
            if index == 0:
                self.assertEqual([r["提醒"] for r in receipt["本次事项"][1:]], [at(6, "14:30"), at(6, "16:10")])
            else:
                self.assertNotIn("2026-11-06", str(receipt))
        self.assertFalse(f.active_triggers())

    def test_separate_named_projects_do_not_share_a_thread_because_roles_match(self):
        from intelligence import route

        f = self.f
        main = f.store.open("a")["main_id"]

        def admit(text):
            part, = f.engine.submit("a", uuid4().hex, main, text)["dispatches"]
            f.drain()
            self.assertEqual(part["status"], "queued")
            return part["target_id"]

        first = admit("朝露项目的负责人是小黄。")
        self.assertEqual(admit("朝露项目的联系人是小卓。"), first)
        second = admit("晚霞项目的经办人是小林。")
        self.assertNotEqual(first, second)
        self.assertEqual(admit("晚霞项目的负责人是小唐。"), second)
        self.assertEqual(admit("朝露项目周四上午十点有评审会。"), first)
        self.assertEqual(admit("晚霞项目周四上午十点有评审会。"), second)
        self.assertFalse(f.active_triggers())

        choices = [{"id": "a", "title": "朝露项目的负责人"}, {"id": "b", "title": "晚霞项目的经办人"}]
        seen = []

        def select(text, catalog):
            seen.extend(c["id"] for c in catalog)
            return {"parts": [{"action": "existing", "text": text, "target": "b"}]}

        route("晚霞项目的负责人是小唐。", choices, model=select)
        self.assertEqual(seen, ["b"])
        self.assertEqual(route("继续修改上次那份", choices)[0]["action"], "clarify")
        self.assertEqual(route("第三个项目预算如何？", [])[0]["action"], "direct")

    def test_meeting_titles_distinguish_two_events_on_the_same_project(self):
        self.say("松塔项目周三上午十点有客户会议，会前半小时提醒我。")
        self.say("松塔项目周三下午三点有复盘会。")
        titles = [e["事项"] for e in self.ask("周三有哪些会议？")["已登记安排"]]
        self.assertEqual(titles, ["松塔客户会议", "松塔复盘会"])
        self.say("松塔项目的复盘会改到周四上午十点。")
        self.assertEqual(self.ask("周四有哪些会议？")["已登记安排"][0]["事项"], "松塔复盘会")
        self.assertEqual(self.f.active_triggers(), [at(4, "09:30")])
