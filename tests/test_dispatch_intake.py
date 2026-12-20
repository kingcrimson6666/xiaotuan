"""Exercise the actual coordinator and secretary against one durable workspace."""
import unittest

from assistant_support import Fixture


class DispatchIntake(unittest.TestCase):
    def fresh(self):
        f = Fixture()
        self.addCleanup(f.close)
        f.set_time("2026-11-02T10:00:00+08:00")
        return f

    def assign(self, f):
        main = f.store.open("a")["main_id"]
        result = f.engine.submit("a", "one", main, "明天9点提醒我交预算", target_id=f.child("原窗口"))
        return result["dispatches"][0]

    def move(self, f, target="新窗口", confirm=False):
        part, = f.store.request("a", "one")["dispatches"]
        return f.engine.redirect("a", part["id"], f.child(target), part["version"], confirm=confirm)

    def delivered(self, f):
        f.restart()
        f.set_time("2026-11-03T09:00:00+08:00")
        f.drain()
        return [n["cid"] for n in f.deliveries()]

    def test_queued_handoff_preserves_one_source_before_and_after_extraction(self):
        for processed in (True, False):
            with self.subTest(processed=processed):
                f = self.fresh()
                self.assign(f)
                if processed:
                    f.drain()
                    old = f.state()["items"][0]
                f.set_time("2026-11-03T07:00:00+08:00")
                self.move(f, "中转")
                self.move(f)
                f.drain()
                state = f.state()
                self.assertEqual([i["cid"] for i in state["items"]], [f.child("新窗口")])
                self.assertEqual([m["cid"] for m in state["memories"]], [f.child("新窗口")])
                if processed:
                    self.assertEqual(state["items"][0]["id"], old["id"])
                self.assertEqual(self.delivered(f), [f.child("新窗口")])

    def test_handoff_never_rearms_stopped_or_privacy_disabled_work(self):
        for operation in ("stop", "disable_target", "disable_source", "forget"):
            with self.subTest(operation=operation):
                f = self.fresh()
                if operation.startswith("disable"):
                    f.cmd("disable_source", f.child("原窗口" if operation == "disable_source" else "新窗口"))
                self.assign(f)
                f.drain()
                if operation == "stop":
                    f.cmd("stop", f.state()["items"][0]["id"])
                if operation == "forget":
                    f.cmd("forget", f.state()["memories"][0]["id"])
                self.move(f)
                self.assertFalse(self.delivered(f))
                if operation != "stop":
                    self.assertFalse(f.state()["memories"])

    def test_confirmed_handoff_keeps_the_old_transcript_and_only_one_grant(self):
        for processed in (True, False):
            with self.subTest(processed=processed):
                f = self.fresh()
                self.assign(f)
                first = f.engine.claim()
                if processed:
                    f.drain()
                self.move(f)
                self.move(f, confirm=True)
                f.engine.finish(first, "completed", answer="旧回合结果")
                self.assertTrue(any(r["text"] == "旧回合结果" for r in
                                    f.store.timeline("a", f.child("原窗口"))["items"]))
                self.assertEqual(self.delivered(f), [f.child("新窗口")])
                self.assertEqual(len(f.state()["items"]), 1)

    def test_completed_correction_moves_future_delivery_without_rerunning(self):
        f = self.fresh()
        self.assign(f)
        f.drain()
        f.engine.finish(f.engine.claim(), "completed", answer="好的")
        self.move(f)
        self.assertIsNone(f.engine.claim())
        self.assertEqual(self.delivered(f), [f.child("新窗口")])

    def test_independent_explicit_reminders_survive_main_window_split(self):
        f = self.fresh()
        main = f.store.open("a")["main_id"]
        text = "明天9点提醒我交预算，另外明天10点提醒我交合同"
        parts = f.engine.submit("a", "mixed", main, text)["dispatches"]
        self.assertEqual(len(parts), 2)
        f.drain()
        self.assertEqual(f.active_triggers(), ["2026-11-03T09:00:00+08:00", "2026-11-03T10:00:00+08:00"])
        f.engine.submit("a", "mixed", main, text)
        self.assertEqual(self.delivered(f), [parts[0]["target_id"]])
        f.set_time("2026-11-03T10:00:00+08:00")
        f.drain()
        self.assertEqual([d["cid"] for d in f.deliveries()], [p["target_id"] for p in reversed(parts)])

    def test_router_cannot_reinterpret_a_hypothesis_or_example_as_a_real_grant(self):
        f = self.fresh()
        main = f.store.open("a")["main_id"]
        for n, text in enumerate(("如果这样说，另外明天9点提醒我交预算", "示例，另外明天9点提醒我交预算",
                                  "不要执行，另外明天9点提醒我交预算", "请帮我解释，另外明天9点提醒我交预算？")):
            f.engine.submit("a", "example" + str(n), main, text)
        f.drain()
        self.assertFalse(f.state()["items"])
