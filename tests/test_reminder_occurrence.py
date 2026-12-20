"""A one-time approval or delay belongs to an occurrence, not the whole plan."""
import unittest

from assistant_support import Fixture


class Occurrences(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.close)
        self.at(2, "10:00")

    def at(self, day, clock):
        self.f.set_time(f"2026-11-{day:02}T{clock}:00+08:00")
        self.f.drain()

    def say(self, text):
        self.f.send("交材料", text)
        self.f.drain()
        items = self.f.state()["items"]
        self.assertEqual(len(items), 1)
        return items[0]

    def test_confirming_one_night_does_not_opt_in_to_every_week(self):
        item = self.say("每周三晚上23点提醒我交材料")
        self.f.cmd("accept", item["id"])
        self.at(4, "23:00")
        self.assertEqual(len(self.f.deliveries()), 1)
        self.f.restart()
        next_item = self.f.state()["items"][0]
        self.assertEqual(next_item["status"], "pending")
        self.assertIn("静默", next_item["reason"])
        self.at(11, "23:00")
        self.assertEqual(len(self.f.deliveries()), 1)

    def test_moving_a_confirmed_exception_cannot_reuse_permission(self):
        item = self.say("明天晚上23点提醒我交材料")
        self.f.cmd("accept", item["id"])
        moved = self.say("交材料改到后天晚上23点")
        self.assertEqual(moved["status"], "pending")
        self.at(4, "23:00")
        self.assertFalse(self.f.deliveries())

    def test_moving_unconfirmed_night_into_day_discards_old_exception(self):
        self.say("明天晚上23点提醒我交材料")
        moved = self.say("交材料改到明天下午3点")
        self.assertEqual(moved["status"], "active")
        self.assertFalse(moved.get("exception_at"))
        self.at(3, "15:00")
        self.assertEqual(len(self.f.deliveries()), 1)

    def test_text_delay_after_delivery_schedules_one_new_event(self):
        self.say("明天9点提醒我交材料")
        self.at(3, "09:00")
        self.assertEqual(len(self.f.deliveries()), 1)
        delayed = self.say("晚两小时")
        self.assertEqual(delayed["remind_at"], "2026-11-03T11:00:00+08:00")
        self.f.restart()
        self.at(3, "11:00")
        self.at(3, "11:01")
        self.assertEqual(len(self.f.deliveries()), 2)

    def test_weekly_text_delay_applies_to_delivered_occurrence_only(self):
        self.say("每周二9点提醒我交材料")
        self.at(3, "09:00")
        self.at(3, "09:05")
        item = self.say("晚两小时")
        self.assertEqual(item["remind_at"], "2026-11-03T11:05:00+08:00")
        self.at(3, "11:05")
        self.assertEqual(len(self.f.deliveries()), 2)
        self.assertEqual(self.f.active_triggers(), ["2026-11-10T09:00:00+08:00"])

    def test_weekly_button_preserves_original_time_and_checks_quiet_hours(self):
        item = self.say("每周二21点提醒我交材料")
        self.at(3, "21:00")
        self.f.cmd("snooze", item["id"], {"minutes": 120}, key="later")
        self.f.cmd("snooze", item["id"], {"minutes": 120}, key="later")
        self.assertEqual(self.f.state()["items"][0]["status"], "pending")
        self.f.cmd("accept", item["id"])
        self.f.restart()
        self.at(3, "23:00")
        self.assertEqual(len(self.f.deliveries()), 2)
        self.assertEqual(self.f.active_triggers(), ["2026-11-10T21:00:00+08:00"])

    def test_delay_before_trigger_never_moves_reminder_earlier(self):
        item = self.say("每周二9点提醒我交材料")
        self.f.cmd("snooze", item["id"], {"minutes": 120})
        self.assertEqual(self.f.active_triggers(), ["2026-11-03T11:00:00+08:00"])
        self.at(3, "11:00")
        self.assertEqual(self.f.active_triggers(), ["2026-11-10T09:00:00+08:00"])

    def test_partial_time_respects_agreed_zone(self):
        self.say("明天按UTC-05:00提醒我交材料")
        item = self.say("上午九点")
        self.assertEqual(item["remind_at"], "2026-11-02T09:00:00-05:00")

    def test_adjusting_only_time_reuses_agreed_calendar_day(self):
        self.say("明天上午九点提醒我交材料")
        item = self.say("交材料改到下午两点")
        self.assertEqual(item["remind_at"], "2026-11-03T14:00:00+08:00")
