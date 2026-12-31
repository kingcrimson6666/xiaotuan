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
