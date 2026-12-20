"""Exercise the same router and recap calls that consume the user's workspace."""
import unittest

from assistant_support import Fixture


class RoutingPrivacy(unittest.TestCase):
    def setUp(self):
        self.f = f = Fixture()
        self.addCleanup(f.close)
        f.set_time("2026-11-02T10:00:00+08:00")
        self.main = f.store.open("a")["main_id"]
        self.cid = f.child("青松经费 6957")
        self.seen = []
        f.engine.router = self.capture

    def capture(self, text, candidates):
        self.seen.extend(candidates)
        return [dict(action="direct", text=text)]

    def ask(self):
        self.f.engine.submit("a","ask",self.main,"上次青松经费和公开预算做得怎样")
        return {c["id"]: c for c in self.seen}

    def send(self, text="青松经费上限是6957元。"):
        self.f.engine.submit("a", "task", self.main, text, target_id=self.cid)

    def test_forget_removes_all_router_channels_including_title_and_recent_input(self):
        f = self.f
        self.send()
        f.drain()
        fact, = f.state()["memories"]
        f.cmd("forget", fact["id"])
        public = f.child("公开")
        f.engine.submit("a","safe",self.main,"公开预算为118元。",target_id=public)
        candidates = self.ask()
        self.assertNotIn("6957", str(candidates))
        self.assertIn("118元", candidates[public]["matched_evidence"])
        self.assertIn("118元", str(candidates[public]["recent_inputs"]))
        self.assertIn("6957", str(f.store.timeline("a",self.cid)))

    def test_private_input_is_hidden_even_before_the_background_queue_runs(self):
        self.send("不记这段，青松经费是6957元")
        self.assertNotIn("6957", str(self.ask()))

    def test_upgrade_masks_legacy_private_titles_before_reindexing_but_keeps_public_ones(self):
        f = self.f
        f.store.assistant = None
        self.send("不记这段，青松经费是6957元")
        public = f.child("公开讨论")
        f.engine.submit("a","safe",self.main,"公开预算118元",target_id=public)
        f.restart()
        f.engine.router = self.capture
        candidates = self.ask()
        self.assertNotIn("6957", str(candidates))
        self.assertEqual(candidates[public]["title"], "公开讨论")
        f.drain()
        f.restart()
        with f.store.tx() as db:
            self.assertNotIn("6957", str(f.engine.candidates(db, "a")))
        self.assertIn("6957",str(f.store.timeline("a",self.cid)))

    def test_upgrade_retracts_a_previously_indexed_fragment_of_a_private_turn(self):
        f = self.f
        child = f.legacy_fragment(self.main, "青松经费上限是6957元。")
        self.assertIn("6957",str(f.state()["memories"]))
        f.restart()
        f.drain()
        self.assertNotIn("6957",str(f.state()["memories"]))
        self.assertNotIn("6957",str(f.store.review("a","2027")))
        self.assertIn("6957",str(f.store.timeline("a",child)))

    def test_disabled_conversation_cannot_be_automatically_chosen_but_remains_manual(self):
        f = self.f
        self.send()
        f.cmd("disable_source", self.cid)
        self.assertNotIn(self.cid, self.ask())
        direct = f.engine.submit("a","manual",self.main,"继续在这里处理",target_id=self.cid)
        self.assertEqual(direct["dispatches"][0]["target_id"],self.cid)

    def test_private_original_covers_every_split_child_and_its_output(self):
        f = self.f
        first, second = "不记这段，分析草稿", "青松预算上限6957元"
        f.engine.router = lambda *_: [dict(action="new", text=t, title="任务") for t in (first, second)]
        f.engine.submit("a","split",self.main,first+"，另外"+second)
        for _ in range(2):
            f.engine.finish(f.engine.claim(),"completed",answer="预算草稿，费用6957元。")
        f.drain()
        self.assertNotIn("6957", str(f.state()["memories"]))
        self.assertNotIn("6957", str(f.store.review("a","2027")))

    def recap(self, callback):
        f = self.f
        self.send()
        f.engine.finish(f.engine.claim(),"completed",answer="预算评审已完成")
        f.drain()
        fact = next(m for m in f.state()["memories"] if m["role"]=="user")
        def build(rows, *args, **kwargs):
            self.assertIn("6957", str(rows))
            callback(fact)
            return dict(text="青松经费合计6957元",sources=[fact["source_id"]])
        f.engine.summarizer = build
        f.engine.router = lambda text,_: [dict(action="summary",text=text)]
        f.engine.submit("a","recap",self.main,"这周我做了什么")
        f.engine.execute(f.engine.claim())
        return fact

    def result(self):
        return self.f.store.request("a","recap")["dispatches"][0]

    def test_revocation_during_summary_cannot_publish_the_old_snapshot(self):
        self.recap(lambda fact:self.f.cmd("forget",fact["id"]))
        result = self.result()
        self.assertEqual(result["status"], "failed")
        self.assertIn("重试", result["error"])
        self.assertFalse(result["sources"])
        self.assertNotIn("6957", str(result))

    def test_router_cannot_save_a_title_computed_before_forget(self):
        f = self.f
        self.send()
        f.drain()
        entry, = f.state()["memories"]
        def route(text, candidates):
            f.cmd("forget", entry["id"])
            return [dict(action="new",text=text,title="旧值6957")]
        f.engine.router = route
        result = f.engine.submit("a","race",self.main,"安排评审")
        part, = result["dispatches"]
        self.assertEqual(part["status"],"clarify")
        self.assertNotIn("旧值",str(f.store.open("a")["conversations"]))

    def test_clean_progress_does_not_restore_a_title_derived_from_forgotten_data(self):
        f = self.f
        self.send()
        f.engine.finish(f.engine.claim(),"completed",answer="好的")
        f.drain()
        entry = next(m for m in f.state()["memories"] if m["role"]=="user")
        f.cmd("forget", entry["id"])
        f.send("青松经费 6957","我已完成新库验收。")
        f.engine.finish(f.engine.claim(),"completed",answer="已收到")
        f.engine.router=lambda text,_: [dict(action="summary",text=text)]
        f.engine.submit("a","recap",self.main,"这周我做了什么")
        f.engine.execute(f.engine.claim())
        self.assertIn("新库验收",str(self.result()["topics"]))
        self.assertNotIn("6957",str(self.result()["topics"]))

    def test_old_summary_is_withdrawn_on_revocation_while_source_chat_remains(self):
        f = self.f
        fact = self.recap(lambda _: None)
        result = self.result()
        self.assertEqual(result["status"],"completed")
        self.assertIn("6957",result["result"])
        f.cmd("forget",fact["id"])
        f.restart()
        self.assertNotIn("6957",str(self.result()))
        self.assertNotIn("6957",str(f.store.source("a",result["result_id"])))
        self.assertFalse(self.result()["sources"])
        self.assertIn("6957",str(f.store.source("a",fact["source_id"])))

    def test_directory_validation_does_not_issue_sql_per_conversation(self):
        f = self.f
        for i in range(35):
            f.child("项目"+str(i))
        with f.store.tx() as db:
            queries = []
            db.set_trace_callback(queries.append)
            result = f.engine.candidates(db,"a")
        self.assertEqual(len(result),36)
        self.assertLessEqual(len(queries), 6)
