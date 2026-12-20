import unittest
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from assistant import briefs
from assistant_support import Fixture


class BriefAcceptance(unittest.TestCase):
    def setUp(self):
        self.f=Fixture()
        self.addCleanup(self.f.close)
        self.at("2026-11-02T08:59")

    def at(self,t):
        self.f.set_time(t+":00+08:00")
        self.f.drain()

    def say(self,text,chat="工作"):
        self.f.send(chat,text)
        self.f.drain()

    def report(self,period="week"):
        self.f.cmd("brief","",dict(period=period))
        return self.f.state()["briefs"][0]

    def test_S29(self):
        self.say("联调编号f891a，只回复收到")
        self.say("青禾周五15点交付汇报，帮我跟进，先准备一份草稿，缺报价")
        for period in ["week","week","month","quarter","year"]:
            report=self.report(period)
            self.assertEqual(report["text"].count("草稿（未发送）"),1)
            self.assertNotRegex(report["text"],"联调编号|只回复收到")
            self.assertTrue(report["sources"])
        self.at("2027-01-01T10:00")
        self.assertNotIn("青禾",self.report("year")["text"])

    def test_S30(self):
        self.f.cmd("settings","",{"day":None,"evening":None})
        self.at("2026-11-02T09:00")
        self.assertFalse(self.f.state()["briefs"])
        self.report()
        self.say("青禾周五15点评审，提前一天上午9点提醒我。")
        self.f.cmd("settings","",{"day":"09:00","evening":"18:00"})
        self.f.restart()
        self.assertEqual(self.f.state()["schedule"],{"day":"09:00","evening":"18:00"})
        self.at("2026-11-03T09:00")
        self.f.restart()
        self.f.drain()
        self.assertEqual(len(self.f.state()["briefs"]),2)
        self.say("青禾那场评审提前到周四下午三点。","改期")
        self.at("2026-11-03T18:00")
        report=self.f.state()["briefs"][0]
        self.assertIn("11-05",report["text"])
        self.assertNotIn("11-06",report["text"])
        self.assertEqual(report["period"],"evening")
        self.assertFalse(self.f.state("b")["briefs"])

    def test_S31(self):
        self.say("请记住换机预算上限为6000元")
        self.at("2027-01-02T10:00")
        self.say("电脑内存不足，想换机","购物")
        self.say("新电脑报价5200元","购物")
        self.assertNotIn("低于预算",self.report()["text"])
        self.say("帮我关注换机报价","购物")
        self.assertIn("低于预算 800 元",self.report()["text"])
        self.say("我已放弃换机","购物")
        self.assertNotIn("低于预算",self.report()["text"])

    def test_S36_brief_does_not_hold_write_lock_or_publish_stale_sources(self):
        self.say("青禾方案已完成")
        fact = self.f.state()["memories"][0]
        self.f.cmd("settings","",{"day":"09:00"})
        self.f.set_time("2026-11-02T09:00:00+08:00")
        ready, release = threading.Event(), threading.Event()
        original = briefs.generate
        def delayed(*args):
            value = original(*args)
            ready.set()
            release.wait(4)
            return value
        with patch.object(briefs,"generate",side_effect=delayed), ThreadPoolExecutor(2) as pool:
            task=pool.submit(self.f.assistant.tick)
            try:
                self.assertTrue(ready.wait(2))
                pool.submit(self.f.cmd,"forget",fact["id"]).result(timeout=1)
                pool.submit(self.f.send,"另一项","新的消息").result(timeout=1)
            finally:
                release.set()
            task.result(timeout=3)
        self.f.drain()
        report,=self.f.state()["briefs"]
        self.assertNotIn("青禾",report["text"])
