"""Simulate several working days and assert observable interventions, including silence."""
from unittest import TestCase

from assistant_support import Fixture


class ProactiveWeek(TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.close)
        self.at("02T10:00")

    def at(self, at):
        self.f.set_time("2026-11-" + at + ":00+08:00")
        self.f.drain()

    def say(self, text, thread="日程"):
        self.f.replay(self.f.send(thread, text))
        self.f.drain()
        self.assertEqual(self.f.state()["failed_inputs"], 0)
        return self.f.state()["items"]

    def project(self, name="云山"):
        return [row for row in self.f.state()["items"] if row["project"] == name]

    def assign(self):
        task, = self.say("云山周五15点交付汇报，帮我跟进，先准备草稿，缺报价，准备需半天")
        return task

    def test_proactive_check_uses_current_plan_once(self):
        self.assign()
        task, = self.say("周五上午没空")
        self.assertEqual(task["remind_at"], "2026-11-05T13:00:00+08:00")
        self.at("05T12:59")
        self.assertFalse(self.f.deliveries())
        self.at("05T13:00")
        alert, = self.f.deliveries()
        self.assertIn("报价", alert["text"])
        self.assertIn("准备", alert["text"])
        self.f.restart()
        self.at("06T09:00")
        self.at("06T15:00")
        self.assertEqual(len(self.f.deliveries()), 1)

    def test_outdated_gap_is_not_reported(self):
        self.assign()
        self.say("云山设备报价为750元", "采购")
        self.at("06T09:01")
        self.assertFalse(self.f.deliveries())
        self.at("06T15:00")
        alert, = self.f.deliveries()
        self.assertNotIn("缺少报价", alert["text"])

    def test_explicit_reminder_has_priority(self):
        task, = self.say("云山周五15点交付汇报，帮我跟进，提前1小时提醒我，先准备草稿，缺报价，准备需半天")
        self.assertEqual(task["remind_at"], "2026-11-06T14:00:00+08:00")
        self.at("06T13:59")
        self.assertFalse(self.f.deliveries())
        self.at("06T14:00")
        self.assertEqual(len(self.f.deliveries()), 1)

    def test_only_independent_signals_on_the_same_project_yield_one_card(self):
        self.say("云山项目周五下午三点有评审会。")
        self.say("云山项目周五下午三点有评审会。")
        self.say("明川项目的议程还没定。", "筹备")
        self.assertFalse(self.f.state()["items"])
        self.say("云山项目的议程还没定。", "筹备")
        pending, = self.project()
        self.assertIn("评审", pending["title"])
        self.assertIn("议程", pending["reason"])
        self.assertEqual((pending["status"], pending["scope"], pending["remind_at"]), ("pending", [], None))
        self.assertFalse(pending["draft"])
        self.assertEqual(len(pending["sources"]), 2)
        self.say("云山项目的议程还没定。", "筹备")
        self.f.restart()
        self.assertEqual(len(self.project()), 1)
        self.at("06T15:00")
        self.assertFalse(self.f.deliveries())
        self.assertEqual(self.project()[0]["status"], "expired")

    def test_accept_opportunity_is_internal_only(self):
        self.say("晨星项目周四上午十点有客户会议。")
        self.say("晨星项目的材料还没准备好。", "资料")
        pending, = self.project("晨星")
        self.f.cmd("accept", pending["id"])
        active, = self.project("晨星")
        self.assertEqual(active["scope"], ["draft"])
        self.assertIn("材料", active["draft"])
        self.assertIn("会后", active["draft"])
        self.assertFalse(active["remind_at"])
        self.at("05T10:00")
        self.assertFalse(self.f.deliveries())

    def test_resolved_clue_and_rejected_suggestion_do_not_return(self):
        self.say("云山项目周五下午三点有评审会。")
        self.say("云山项目议程没定。")
        pending, = self.project()
        self.f.cmd("reject", pending["id"])
        self.say("云山项目还缺会议材料。")
        self.f.restart()
        self.say("云山项目的资料仍未齐。")
        self.assertEqual([i["status"] for i in self.project()], ["rejected"])
        self.say("晨星项目周五下午两点有评审会。")
        self.say("晨星项目的材料还没准备好。")
        self.say("晨星项目材料已经备齐了。")
        self.assertFalse([x for x in self.project("晨星") if x["status"] in {"active", "pending"}])

    def test_private_or_quiet_input_does_not_propose(self):
        self.say("云山项目周五下午三点有会议。")
        for msg in ("引用：云山项目的议程还没定。", "云山项目的议程还没定吗？",
                    "不记这段，云山项目的资料还没准备好。"):
            self.say(msg, "其他")
        self.assertFalse(self.f.state()["items"])
        self.f.cmd("settings", "", {"work_mode": "quiet"})
        self.say("云山项目的议程还没定。")
        self.assertFalse(self.f.state()["items"])

    def test_silence_before_deadline_after_delivery_and_different_project(self):
        self.say("云山项目周五15点还没收到报价就提醒我。")
        self.say("新月项目周五15点还没收到报价就提醒我。", "另一件事")
        self.say("云山项目的报价已经收到了。", "采购")
        self.assertEqual(self.project()[0]["status"], "completed")
        self.at("06T14:59")
        self.assertFalse(self.f.deliveries())
        self.at("06T15:00")
        alert, = self.f.deliveries()
        self.assertIn("新月", alert["text"])
        self.assertNotIn("云山", alert["text"])
        self.assertIn("确认", alert["text"])

    def test_silence_for_quiet_policy_does_not_suppress_requested_reminder(self):
        self.f.cmd("settings", "", {"work_mode": "quiet"})
        self.assign()
        self.say("周五9点提醒我查快递", "家里")
        self.at("06T09:00")
        self.at("06T15:00")
        alert, = self.f.deliveries()
        self.assertIn("快递", alert["text"])

    def test_review_and_followup_clocks_are_separate(self):
        tasks = self.say("周五上午9点到10点有云山评审会，提前半小时提醒我，会后15分钟提醒我整理纪要。")
        self.assertEqual(len(tasks), 2)
        self.assertEqual(self.f.active_triggers(),
                         ["2026-11-06T08:30:00+08:00", "2026-11-06T10:15:00+08:00"])
        self.at("06T08:30")
        self.f.restart()
        self.at("06T10:14")
        self.assertEqual(len(self.f.deliveries()), 1)
        self.at("06T10:15")
        self.assertEqual(len(self.f.deliveries()), 2)
        self.assertIn("整理纪要", self.f.deliveries()[0]["text"])

    def test_no_inferred_followup_time(self):
        tasks = self.say("周五上午9点有评审会，会后半小时提醒我整理纪要。")
        self.assertEqual([x["status"] for x in tasks], ["needs_time"])
        self.assertFalse(self.f.active_triggers())
        self.assertIn("结束", tasks[0]["reason"])

    def test_pause_or_revoke_during_reschedule(self):
        task = self.assign()
        self.f.cmd("pause", task["id"])
        self.say("周五上午没空")
        self.at("05T13:00")
        self.f.cmd("stop", task["id"])
        self.at("06T15:00")
        self.assertFalse(self.f.deliveries())
