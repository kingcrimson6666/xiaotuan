import unittest
from assistant_support import Fixture
from store import Error


class AssistantTest(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.close)
        self.f.set_time("2026-11-02T10:00:00+08:00")

    def test_delivery(self):
        f = self.f
        f.send("预算", "我答应小林在周五 15 点的评审前把青禾预算给她。帮我跟进，提前一天上午 9 点提醒，先整理一份草稿。")
        f.drain()
        self.assertEqual(f.active_triggers(), ["2026-11-05T09:00:00+08:00"])
        f.set_time("2026-11-03T10:00:00+08:00")
        change = f.send("其他", "青禾那场评审提前到周四下午三点。")
        f.replay(change)
        f.drain()
        self.assertEqual(f.active_triggers(), ["2026-11-04T09:00:00+08:00"])
        f.set_time("2026-11-04T09:00:00+08:00")
        f.drain()
        f.restart()
        f.drain()
        self.assertEqual(len(f.deliveries()), 1)
        delivery = f.deliveries()[0]
        self.assertEqual(f.store.source("a", delivery["id"])["kind"], "assistant_notice")
        self.assertGreater(delivery["seq"], 0)
        f.store.mark_read("a", delivery["cid"], delivery["seq"])
        f.send("预算", "预算表已经发给小林了。")
        f.drain()
        f.set_time("2026-11-06T16:00:00+08:00")
        f.drain()
        self.assertEqual(len(f.deliveries()), 1)
        self.assertEqual(f.state()["items"][0]["status"], "completed")

    def test_control(self):
        f = self.f
        f.send("预算", "明天上午九点提醒我交预算。")
        f.drain()
        item = f.state()["items"][0]
        with self.assertRaises((ValueError,Error)):
            f.cmd("stop",item["id"],account="b")
        f.cmd("stop",item["id"],key="cancel")
        f.cmd("stop",item["id"],key="cancel")
        with self.assertRaises(Error):
            f.cmd("resume",item["id"],key="cancel")
        f.restart()
        f.set_time("2026-11-03T09:00:00+08:00")
        f.drain()
        self.assertFalse(f.deliveries())

    def test_cross_chat_date_only_change_preserves_the_agreed_time_and_weekly_sources(self):
        f = self.f
        f.send("预算", "我答应小林在周五15点的评审前把青禾预算给她。帮我跟进，提前一天上午9点提醒。")
        f.drain()
        original, = f.state()["items"]
        f.set_time("2026-11-03T10:00:00+08:00")
        change = f.send("会议", "青禾预算改到下周二。")
        f.replay(change)
        f.drain()
        item, = f.state()["items"]
        self.assertEqual(item["id"], original["id"])
        self.assertEqual(item["due_at"], "2026-11-10T15:00:00+08:00")
        self.assertEqual(f.active_triggers(), ["2026-11-09T09:00:00+08:00"])
        self.assertEqual(len(item["sources"]), 2)
        self.assertEqual({f.store.source("a", source)["conversation_id"] for source in item["sources"]},
                         {f.child("预算"), f.child("会议")})
        f.set_time("2026-11-05T09:00:00+08:00")
        f.drain()
        self.assertFalse(f.deliveries())
        f.set_time("2026-11-09T09:00:00+08:00")
        f.restart()
        f.drain()
        self.assertEqual(len(f.deliveries()), 1)
        f.send("会议", "青禾预算表已经发给小林了。")
        f.drain()
        f.cmd("brief", "", {"period": "week"})
        review = f.state()["briefs"][0]
        self.assertIn("已完成\n• 青禾预算（用户自述）", review["text"])
        self.assertEqual(len(review["sources"]), 3)

    def test_date_only_change_uses_the_original_agreement_timezone(self):
        f = self.f
        f.send("预算", "我答应小林在周五15点的评审前把青禾预算给她，UTC-05:00。")
        f.drain()
        item, = f.state()["items"]
        self.assertEqual(item["due_at"], "2026-11-06T15:00:00-05:00")
        f.set_time("2026-11-03T10:00:00+08:00")
        f.send("会议", "青禾预算改到下周二。")
        f.drain()
        updated, = f.state()["items"]
        self.assertEqual(updated["id"], item["id"])
        self.assertEqual(updated["due_at"], "2026-11-10T15:00:00-05:00")

    def test_history_cannot_authorize(self):
        f = self.f
        cid = f.child("归档")
        f.store.apply_history("a",cid,[{"id":"remote", "role":"user","text":"明天上午九点提醒我交预算。","created_at":f.now.isoformat()}],None)
        f.drain()
        self.assertFalse(f.state()["items"])

    def test_forget_restart(self):
        f = self.f
        f.send("偏好","我住在杭州，喜欢周末去西湖。")
        f.drain()
        memory = f.state()["memories"][0]
        self.assertFalse(f.state("b")["memories"])
        f.cmd("forget",memory["id"])
        f.restart()
        f.drain()
        self.assertFalse(f.state()["memories"])
        self.assertFalse(f.store.review("a","2027")[0])

    def test_brief(self):
        f = self.f
        f.send("预算","我答应小林明天交青禾预算。")
        f.drain()
        f.cmd("brief","",{"period":"week"})
        self.assertIn("青禾",f.state()["briefs"][0]["text"])
        self.assertFalse(f.state("b")["briefs"])

    def test_archived_is_visible_in_items_only(self):
        f=self.f
        f.send("预算","明天上午九点提醒我交预算。")
        f.drain()
        f.store.patch("a",f.child("预算"),1,archived=True)
        f.set_time("2026-11-03T09:00:00+08:00")
        f.drain()
        self.assertFalse(f.deliveries())
        self.assertIn("预算",f.state()["items"][0]["notice"])

    def test_native_replay_both_orders(self):
        f=self.f
        for i,city in enumerate(["杭州","宁波"]):
            cid=f.child(city)
            text="我喜欢"+city+"的秋天，平时周末在这里骑车。"
            sub="native-"+str(i)
            def receipt():
                f.cmd("native_turn",cid,{"submission_id":sub,"text":text})
                f.drain()
            def history():
                f.store.apply_history("a",cid,[dict(id="row",role="user",text=text,
                    submission_id=sub,created_at=f.now.isoformat())],None)
                f.drain()
            for step in ([receipt,history] if i else [history,receipt]):
                step()
            with f.store.tx() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM pa_mem_sources WHERE cid=?",(cid,)).fetchone()[0],1)

    def test_bad_input_does_not_starve_other_sessions(self):
        from unittest.mock import patch
        f=self.f
        f.send("异常","不合法格式的输入")
        f.send("正常","明天上午九点提醒我交预算。")
        from assistant import memory
        original=memory.ingest
        def fail_one(*args):
            if "不合法" in args[-2]:
                raise ValueError("invalid")
            return original(*args)
        with patch.object(memory,"ingest",fail_one):
            f.drain()
        self.assertEqual(len(f.active_triggers()),1)
        self.assertEqual(f.state()["failed_inputs"],1)
