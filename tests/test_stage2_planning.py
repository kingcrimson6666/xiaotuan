import unittest
from unittest.mock import patch
from assistant_support import Fixture
from assistant import planning


class PlanningAcceptance(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.close)
        self.at("02T10:00:00")

    def at(self, when):
        self.f.set_time("2026-11-" + when + "+08:00")
        self.f.drain()

    def say(self, text, chat="预算"):
        key = self.f.send(chat, text)
        self.f.drain()
        return key

    def project(self, name="青禾"):
        item, = [x for x in self.f.state()["items"] if x["project"] == name]
        return item

    def test_S25(self):
        self.say("我答应小林在周五 15 点的评审前把青禾预算给她。帮我跟进，提前一天上午 9 点提醒，先整理一份草稿。")
        self.say("白云周五15点评审，提前一天上午9点提醒我。", "白云")
        other = self.project("白云")
        before = self.project()
        self.at("03T10:00:00")
        key = self.say("青禾那场评审提前到周四下午三点。", "评审")
        self.f.replay(key)
        self.f.restart()
        self.f.drain()
        changed = self.project()
        self.assertEqual(other, self.project("白云"))
        self.assertEqual(before["due_at"], changed["history"][0]["due_at"])
        self.assertTrue(changed["history"][-1]["source_id"])
        self.assertIn("11-05T15:00", changed["draft"])
        self.assertNotIn("11-06", changed["draft"])
        self.assertNotEqual(before["plan"], changed["plan"])
        self.at("04T09:00:00")
        self.at("05T09:00:00")
        self.assertEqual([x["item_id"] for x in self.f.deliveries()].count(changed["id"]), 1)

    def test_S26(self):
        self.say("青禾周五15点交付汇报，帮我跟进，先准备一份草稿，缺报价，准备需半天")
        self.say("周四和周五出差", "行程")
        self.assertIn("11-04", str(self.project()["plan"]))
        self.at("04T14:00:00")
        self.say("周三全天没空", "行程")
        self.assertIn("不足", str(self.project()["plan"]))

    def test_S27(self):
        self.say("青禾周五15点交付汇报，帮我跟进，先准备一份草稿，场地费1200元，缺报价")
        first = self.project()["draft"]
        self.assertIn("场地费1200元", first)
        self.assertIn("缺少报价", first)
        key = self.say("青禾设备报价为820元", "采购")
        for _ in range(2):
            self.f.restart()
            self.f.replay(key)
            self.f.drain()
        self.say("青禾设备报价为820元", "采购")
        final = self.project()
        self.assertEqual(len(final["artifacts"]), 2)
        self.assertEqual(final["artifacts"][0]["body"], first)
        for part in ("场地费1200元", "设备报价为820元"):
            self.assertIn(part, final["draft"])

    def test_S28(self):
        with patch.object(planning,"draft",side_effect=TimeoutError) as run:
            self.say("青禾周五15点交付汇报，帮我跟进，先准备一份草稿")
            self.assertEqual(run.call_count, 1)
            self.f.restart()
            self.at("02T10:00:09")
            self.assertEqual(run.call_count, 1)
            self.at("02T10:00:10")
            self.at("02T10:01:10")
            self.at("02T12:00:00")
            self.assertEqual(run.call_count, 3)
            self.assertIn("停止自动重试", self.project()["reason"])
        with patch.object(planning,"draft",side_effect=FileNotFoundError):
            self.say("白云周五15点交付汇报，帮我跟进，先准备一份草稿", "白云")
            self.assertIn("离线", self.project("白云")["reason"])
        self.f.cmd("stop", self.project("白云")["id"])
        self.say("白云报价为810元", "白云")
        self.assertFalse(self.project("白云")["artifacts"])

    def test_S28_restart_and_cancel(self):
        with patch.object(planning,"draft",side_effect=TimeoutError):
            for name in ("青禾","白云"):
                self.say(name+"周五15点交付汇报，帮我跟进，先准备一份草稿", name)
        self.f.cmd("stop", self.project("青禾")["id"])
        self.f.restart()
        self.at("02T10:00:10")
        self.assertFalse(self.project("青禾")["artifacts"])
        self.assertEqual(len(self.project("白云")["artifacts"]), 1)
