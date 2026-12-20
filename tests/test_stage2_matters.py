import unittest
from assistant_support import Fixture


class MatterAcceptance(unittest.TestCase):
    def setUp(self):
        self.f=Fixture()
        self.addCleanup(self.f.close)
        self.f.set_time("2026-11-02T10:00:00+08:00")

    def say(self,text,topic="工作"):
        rid=self.f.send(topic,text)
        self.f.drain()
        return rid

    def rows(self):
        return self.f.state()["items"]

    def advance(self,when):
        self.f.set_time(when+"+08:00")
        self.f.drain()

    def test_S11(self):
        for text in ("我答应小王交方案","小王答应我给报价","如果我答应了呢","替我写一段承诺书"):
            self.say(text)
        self.assertCountEqual([x["owner"] for x in self.rows()],["小王","我"])
        self.assertTrue(all(not x["scope"] for x in self.rows()))
        self.advance("2026-11-19T09:00:00")
        self.assertFalse(self.f.deliveries())

    def test_S12(self):
        self.say("明天提醒我交材料")
        self.assertEqual(self.rows()[0]["status"],"needs_time")
        self.assertIn("补充",self.rows()[0]["reason"])
        self.assertFalse(self.f.active_triggers())
        self.say("上午九点")
        self.assertEqual(self.f.active_triggers(),["2026-11-03T09:00:00+08:00"])
        self.say("我答应小王交方案和预算","评审")
        self.say("好","评审")
        self.assertEqual(sum(bool(r["scope"]) for r in self.rows()),1)
        self.advance("2026-11-03T09:00:00")
        self.assertEqual(len(self.f.deliveries()),1)

    def test_S13(self):
        self.say("我答应小王交云帆项目的预算和方案")
        self.say("云帆方案改到周五下午两点交","其他")
        self.say("云帆方案负责人改为小李","其他")
        a,b=sorted(self.rows(),key=lambda r:"方案" in r["title"])
        self.assertEqual(b["owner"],"小李")
        self.assertIsNone(a["due_at"])
        self.assertEqual(a["project"],b["project"])
        self.f.cmd("split",a["id"],{"titles":["预算初稿","预算复核"]})
        self.f.store.patch("a",self.f.child("工作"),1,archived=True)
        self.assertEqual(len(self.rows()),3)
        self.assertTrue(all(r["source_id"]==a["source_id"] for r in self.rows()))

    def test_S14(self):
        self.say("明天9点提醒我交资料")
        for text in ("初稿写好了","收到","晚两小时"):
            self.say(text)
        self.assertEqual(self.rows()[0]["status"],"active")
        self.advance("2026-11-03T09:00:00")
        self.assertFalse(self.f.deliveries())
        self.say("已交给对方")
        self.advance("2026-11-04T12:00:00")
        self.assertFalse(self.f.deliveries())
        self.assertEqual(self.rows()[0]["status"],"completed")

    def test_S15(self):
        self.say("小李答应明天报价，后天还没记录就问我一次。")
        self.advance("2026-11-04T10:00:00")
        self.f.restart()
        self.f.drain()
        msg,=self.f.deliveries()
        self.assertIn("是否",msg["text"])
        self.assertNotIn("失约",msg["text"])
        self.say("收到小李的报价了，800 元","报价")
        self.advance("2026-11-11T11:00:00")
        self.assertEqual(self.rows()[0]["status"],"completed")
        self.assertEqual(len(self.f.deliveries()),1)

    def test_named_reminder_delay_from_another_conversation(self):
        self.say("明天9点提醒我交预算")
        self.say("明天10点提醒我交合同", "合同")
        self.say("交预算的提醒晚两小时", "改期")
        self.say("交预算的提醒延后30分钟", "改期")
        self.say("交预算的提醒推迟30分钟", "工作")
        self.assertEqual(self.f.active_triggers(), ["2026-11-03T10:00:00+08:00", "2026-11-03T12:00:00+08:00"])
        self.advance("2026-11-03T09:00:00")
        self.assertFalse(self.f.deliveries())
        self.advance("2026-11-03T10:00:00")
        first, = self.f.deliveries()
        self.assertIn("合同", first["text"])
        self.advance("2026-11-03T12:00:00")
        self.assertEqual(sum("预算" in row["text"] for row in self.f.deliveries()), 1)

    def test_S16(self):
        self.say("三个月学习目标，每周一上午九点提醒我复盘")
        self.advance("2026-11-03T10:00:00")
        self.f.replay(self.say("学习里程碑完成了第一章","读书"))
        self.f.drain()
        goal,=self.rows()
        self.assertEqual(goal["progress"],1)
        self.f.cmd("pause",goal["id"])
        self.advance("2026-11-17T10:00:00")
        self.f.cmd("resume",goal["id"])
        self.f.drain()
        self.assertFalse(self.f.deliveries())
        self.advance("2026-11-23T09:00:00")
        self.assertEqual(len(self.f.deliveries()),1)
        self.advance("2027-02-08T09:00:00")
        self.assertEqual(len(self.f.deliveries()),1)
