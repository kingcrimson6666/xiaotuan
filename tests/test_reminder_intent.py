"""Controls are user actions. Test actual deliveries across conversations and restarts."""
import unittest

from assistant_support import Fixture


class ReminderIntent(unittest.TestCase):
    def fresh(self):
        f = Fixture()
        self.addCleanup(f.close)
        f.set_time("2026-11-02T10:00:00+08:00")
        return f

    def test_named_cancellation_never_creates_a_new_reminder(self):
        for text in ("取消明天9点交预算的提醒", "把交预算的提醒取消掉", "请撤销交预算的提醒。",
                     "以后不要再提醒我交预算", "交预算的提醒不用了"):
            with self.subTest(text=text):
                f = self.fresh()
                f.send("预算", "明天9点提醒我交预算")
                f.send("合同", "明天9点提醒我交合同")
                f.drain()
                f.replay(f.send("其他", text))
                f.drain()
                f.restart()
                f.set_time("2026-11-03T09:00:00+08:00")
                f.drain()
                self.assertEqual([d["cid"] for d in f.deliveries()], [f.child("合同")])
                self.assertEqual(len(f.state()["items"]), 2)

    def test_questions_negation_and_unrelated_preferences_keep_existing_grants(self):
        for text in ("不要取消提醒", "别停止跟进", "取消提醒？", "如何取消提醒", "以后不要再用表格",
                     "提醒取消了吗", "不要暂停提醒", "不用取消明天9点交预算的提醒",
                     "别把交预算的提醒取消了", "取消明天9点取快递的提醒"):
            with self.subTest(text=text):
                f = self.fresh()
                f.send("工作", "明天9点提醒我交预算")
                f.drain()
                before = f.state()["items"]
                f.send("工作", text)
                f.drain()
                self.assertEqual([(i["id"], i["revision"]) for i in f.state()["items"]],
                                 [(before[0]["id"], 1)])

    def test_named_pause_and_resume_are_scoped_even_after_snoozing(self):
        f = self.fresh()
        f.send("生活", "明天9点提醒我取快递")
        f.send("生活", "明天10点提醒我买牛奶")
        f.send("其他", "请暂停取快递的提醒")
        f.drain()
        self.assertEqual(f.active_triggers(), ["2026-11-03T10:00:00+08:00"])
        f.send("其他", "恢复取快递的提醒")
        f.drain()
        self.assertEqual(len(f.active_triggers()), 2)
        item = next(i for i in f.state()["items"] if "快递" in i["title"])
        f.cmd("snooze", item["id"], {"minutes": 90})
        f.send("其他", "取消取快递的提醒")
        f.drain()
        self.assertEqual(f.active_triggers(), ["2026-11-03T10:00:00+08:00"])

    def test_reminder_to_cancel_a_subscription_is_still_a_new_task(self):
        f = self.fresh()
        f.send("生活", "明天9点提醒我取消订阅")
        f.drain()
        self.assertEqual(f.active_triggers(), ["2026-11-03T09:00:00+08:00"])

    def test_specific_title_wins_over_a_shorter_name(self):
        f = self.fresh()
        f.send("项目", "明天9点提醒我交预算")
        f.send("项目", "明天10点提醒我交预算初稿")
        f.send("另一个", "取消交预算初稿的提醒")
        f.drain()
        self.assertEqual(f.active_triggers(), ["2026-11-03T09:00:00+08:00"])
        self.assertEqual([i["title"] for i in f.state()["items"] if i["status"]=="cancelled"],["交预算初稿"])

    def test_natural_title_including_de_is_matched_in_another_chat(self):
        f = self.fresh()
        f.send("项目", "明天9点提醒我回复王总的邮件")
        f.send("其他", "取消回复王总的邮件的提醒")
        f.drain()
        self.assertFalse(f.active_triggers())

    def test_clock_and_day_distinguish_same_title_across_chats(self):
        f = self.fresh()
        f.send("甲", "明天9点提醒我交预算")
        f.send("乙", "明天10点提醒我交预算")
        f.send("丙", "后天9点提醒我交预算")
        f.send("其他", "取消明天上午九点交预算的提醒")
        f.drain()
        self.assertEqual({i["cid"]:i["status"] for i in f.state()["items"]},
                         {f.child("甲"):"cancelled",f.child("乙"):"active",f.child("丙"):"active"})
        f.restart()
        f.set_time("2026-11-03T10:00:00+08:00")
        f.drain()
        self.assertEqual([d["cid"] for d in f.deliveries()], [f.child("乙")])

    def test_a_wrong_or_invalid_time_is_not_permission_to_cancel_a_similar_reminder(self):
        for text in ("取消明天10点交预算的提醒","请停掉后天9点交预算的提醒",
                     "暂停明天25点交预算的提醒","取消11月31号9点交预算的提醒"):
            with self.subTest(text=text):
                f = self.fresh()
                f.send("工作", "明天9点提醒我交预算")
                f.send("其他", text)
                f.drain()
                self.assertEqual(f.active_triggers(), ["2026-11-03T09:00:00+08:00"])

    def test_pause_and_resume_by_time_only_keep_other_local_alarms(self):
        f = self.fresh()
        f.send("工作", "明天9点提醒我交预算")
        f.send("工作", "明天10点提醒我交合同")
        f.send("工作", "暂停明天上午九点的提醒")
        f.drain()
        self.assertEqual(f.active_triggers(), ["2026-11-03T10:00:00+08:00"])
        f.send("工作", "恢复明天9点的提醒")
        f.drain()
        self.assertEqual(len(f.active_triggers()), 2)

    def test_unmatched_control_in_empty_chat_does_not_authorize_anything(self):
        f = self.fresh()
        for command in ("取消明天9点交预算的提醒", "暂停周三上午十点的提醒", "恢复交合同的提醒"):
            f.send("新会话", command)
        f.drain()
        self.assertEqual(f.state()["items"], [])

    def test_new_commitment_with_deadline_does_not_get_lost_as_an_edit(self):
        f = self.fresh()
        f.send("工作", "我答应小林交青禾预算，截止周五15点，提前一天上午9点提醒我。")
        f.drain()
        self.assertEqual(f.active_triggers(), ["2026-11-05T09:00:00+08:00"])
        self.assertEqual(f.state()["items"][0]["due_at"], "2026-11-06T15:00:00+08:00")
        f.send("其他", "青禾预算的截止时间改到周四")
        f.drain()
        self.assertEqual(f.active_triggers(), ["2026-11-04T09:00:00+08:00"])
