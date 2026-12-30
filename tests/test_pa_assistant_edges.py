import json
import unittest

from assistant_support import Fixture
from assistant import memory
from security.memory_relay import recall_for_turn

NOW = "2026-11-02T10:00:00+08:00"


class AssistantEdges(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.close)
        self.f.set_time(NOW)

    def say(self, msg, chat="日程"):
        self.f.send(chat, msg)
        self.f.drain()
        self.assertEqual(self.f.state()["failed_inputs"], 0)
        return self.f.state()["items"]

    def test_identical_explicit_duplicate_with_a_new_request_id(self):
        msg = "明天上午9点开会，提前半小时提醒我"
        self.say(msg)
        self.f.restart()
        self.say(msg)
        self.f.set_time("2026-11-03T08:30:00+08:00")
        self.f.drain()
        self.assertEqual(len(self.f.deliveries()), 1)

    def test_due_clock_can_cancel_a_lead_alert(self):
        self.say("明天上午9点开会，提前半小时提醒我")
        self.say("明天上午10点开会，提前半小时提醒我")
        self.say("取消明天9点开会的提醒", "安排")
        self.assertEqual(self.f.active_triggers(), ["2026-11-03T09:30:00+08:00"])

    def test_move_single_alert_and_reservation_by_original_time(self):
        self.say("周五9点开会，提前半小时提醒我")
        self.say("周五10点开会，提前半小时提醒我")
        self.say("周五9点的会议改到周四14点")
        self.assertEqual(self.f.active_triggers(),
                         ["2026-11-05T13:30:00+08:00", "2026-11-06T09:30:00+08:00"])
        self.say("取消周四14点的会议")
        self.assertEqual(self.f.active_triggers(), ["2026-11-06T09:30:00+08:00"])
        with self.f.store.tx() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM pa_item_window").fetchone()[0], 1)

    def test_change_project_meeting_without_end_preserves_duration(self):
        self.say("云帆周五上午9点到11点开会，提前半小时提醒我，会后15分钟提醒我写结论")
        self.say("云帆那场会议改到周四下午两点。", "工作")
        self.assertEqual(self.f.active_triggers(),
                         ["2026-11-05T13:30:00+08:00", "2026-11-05T16:15:00+08:00"])

    def test_unrelated_event_does_not_move_solo_meeting(self):
        self.say("云帆周五9点开会，提前半小时提醒我")
        self.say("星河周五9点的会议改到周四14点")
        self.assertEqual(self.f.active_triggers(), ["2026-11-06T08:30:00+08:00"])

    def test_cancellation_question_and_past_denial_are_inert(self):
        for query in ("我没让你明天9点提醒我", "我没说要明天9点提醒我", "我没有请你明天9点通知我"):
            self.assertFalse(self.say(query))
        self.say("明天9点开会，提前半小时提醒我")
        self.say("周二9点的会议要取消吗？")
        self.assertEqual(self.f.active_triggers(), ["2026-11-03T08:30:00+08:00"])

    def test_scheduling_a_meeting_with_alert_blocks_the_slot(self):
        self.say("云山周五15点交付汇报，帮我跟进，准备需半天", "任务")
        self.say("周五上午10点开会，提前半小时提醒我")
        prepared, = [i for i in self.f.state()["items"] if i["project"] == "云山"]
        self.assertIn("11-05T13:00", prepared["plan"][0])

    def test_before_after_alerts_move_and_cancel_as_a_pair(self):
        self.say("周五9点到10点开会，提前半个小时提醒我，会后15分钟提醒我整理纪要")
        self.say("周五9点的会议改到周四14点到16点")
        self.assertEqual(self.f.active_triggers(),
                         ["2026-11-05T13:30:00+08:00", "2026-11-05T16:15:00+08:00"])
        self.say("取消周三14点的会议")
        self.assertEqual(len(self.f.active_triggers()), 2)
        self.say("取消周四14点的会议")
        self.assertFalse(self.f.active_triggers())

    def test_weekday_and_daily_alerts(self):
        for period, monday in (("每天", False), ("每个工作日", True)):
            with self.subTest(period=period):
                f = Fixture()
                self.addCleanup(f.close)
                f.set_time("2026-11-06T09:00:00+08:00")
                f.send("工作", period + "下午六点提醒我写日报")
                f.drain()
                f.set_time("2026-11-06T18:00:00+08:00")
                f.drain()
                self.assertEqual(len(f.deliveries()), 1)
                f.restart()
                day = "09" if monday else "07"
                self.assertEqual(f.active_triggers(), [f"2026-11-{day}T18:00:00+08:00"])

    def test_completion_requires_consistent_subject(self):
        self.say("我答应小明周五15点前交海风预算，提前半小时提醒我")
        self.say("我已经发了邀请函。")
        self.assertTrue(self.f.active_triggers())

    def test_repeated_rejections_mute_weak_signals_only(self):
        for name in ("正蓝", "芽黄", "翠绿"):
            self.say(name + "项目周五下午三点有评审会。", name)
            self.say(name + "项目议程还没定。", name)
            offers = [x for x in self.f.state()["items"] if x["status"] == "pending"]
            if name != "翠绿":
                self.assertEqual(len(offers), 1)
                self.f.cmd("reject", offers[0]["id"])
            else:
                self.assertFalse(offers)
        self.f.restart()
        self.say("明天上午9点提醒我看翠绿项目议程。")
        self.assertEqual(len(self.f.active_triggers()), 1)
        self.f.set_time("2026-11-10T09:00:00+08:00")
        self.say("银灰项目周五下午三点有评审会。")
        self.say("银灰项目议程还没定。")
        self.assertEqual(len([x for x in self.f.state()["items"] if x["status"] == "pending"]), 1)

    def test_acknowledgment_comes_from_live_item_and_bound_turn(self):
        f = self.f
        cid = f.child("日程")
        with f.store.tx(True) as db:
            db.execute("CREATE TABLE hermes_bindings(account,conversation_id,logical_id)")
            db.execute("INSERT INTO hermes_bindings VALUES('a',?,'bound')", (cid,))
        query = "明天上午9点开会，提前半小时提醒我"
        item, = self.say(query)

        def read(prompt):
            ctx = recall_for_turn(f.store.path, "a", "bound", prompt, now=f.now.isoformat())
            return json.loads(ctx[ctx.index("{"):]).get("本次事项", [])

        receipt, = read(query)
        self.assertEqual(receipt["提醒"], item["remind_at"])
        self.assertEqual(receipt["状态"], "已设置站内提醒")
        self.assertFalse(recall_for_turn(f.store.path, "a", "unbound", query, now=NOW))
        self.assertFalse(recall_for_turn(f.store.path, "b", "bound", query, now=NOW))
        f.cmd("stop", item["id"])
        self.assertNotIn("已设置站内提醒", str(read(query)))
        f.cmd("disable_source", cid)
        self.assertNotIn(item["remind_at"], str(recall_for_turn(f.store.path, "a", "bound", query, now=NOW)))

    def test_voice_of_another_person_is_not_an_alert(self):
        for text in ("他说半小时后提醒我", "我上次让同事明天9点通知我", "我会提醒小郑明天通知我",
                     "明天早上9点能不能通知我一下？", "小林已经提醒我明天10点开会", "别叫我明天上午9点开会"):
            with self.subTest(text=text):
                self.say(text)
                self.assertFalse(self.f.active_triggers())

    def test_temporary_lodging_is_not_a_change_of_home(self):
        self.say("我住在苏州")
        self.say("我住在南京万象酒店出差")
        with self.f.store.tx() as db:
            self.assertEqual([m["text"] for m in memory.recall(db, "a", "我住在哪？", NOW)], ["我住在苏州"])
