import unittest
from assistant_support import Fixture
from assistant import usage


class Limits(unittest.TestCase):
    def setUp(self):
        self.f=Fixture()
        self.addCleanup(self.f.close)
        self.f.set_time("2026-11-02T10:00:00+08:00")

    def test_S34(self):
        f=self.f
        for hour in range(25):
            f.set_time(f"2026-11-{2+hour//24:02}T{hour%24:02}:00:00+08:00")
            f.drain()
        f.cmd("settings","",{"background_tokens":0})
        rid=f.send("评审","明天9点提醒我交预算")
        for _ in range(100):
            f.replay(rid)
        f.drain()
        self.assertEqual(len(f.state()["items"]),1)
        with f.store.tx(True) as db:
            self.assertFalse(usage.reserve(db,"a","job","draft",1,f.now))
        f.set_time("2026-11-04T09:00:00+08:00")
        f.drain()
        d,=f.deliveries()
        f.store.mark_read("a",d["cid"],d["seq"])
        f.cmd("stop",d["item_id"])
        self.assertEqual(f.state()["usage"]["requests"],0)

    def test_global_slot_idempotence_and_limits(self):
        f=self.f
        for who in ("a","b"):
            f.cmd("settings","",{"background_tokens":100},account=who)
        with f.store.tx(True) as db:
            def reserve(who,key,n):
                return usage.reserve(db,who,key,"draft",n,f.now)
            self.assertTrue(reserve("a","用户原文",80))
            self.assertFalse(reserve("b","x",50))
            self.assertTrue(usage.settle(db,"a","用户原文",60,None))
            self.assertFalse(usage.settle(db,"a","用户原文",60,0))
            self.assertFalse(reserve("a","用户原文",20))
            self.assertFalse(reserve("a","another",41))
            self.assertTrue(reserve("b","x",50))
            self.assertNotIn("用户原文",str([tuple(x) for x in db.execute("SELECT * FROM pa_usage")]))
        f.restart()
        self.assertEqual(f.state()["usage"]["tokens"],60)
        self.assertIsNone(f.state()["usage"]["cost_micros"])
        self.assertEqual(f.state("b")["usage"]["reserved"],50)
        f.set_time("2026-11-02T10:05:00+08:00")
        with f.store.tx(True) as db:
            self.assertTrue(reserve("a","new",40))
            self.assertFalse(usage.settle(db,"b","x",2,4))
        self.assertEqual(f.state("b")["usage"]["uncertain"],50)
