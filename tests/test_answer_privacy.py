"""A reply may be delivered before its input. Delivery is independent from recall."""
import unittest

from assistant import memory
from assistant_support import Fixture


class AnswerPrivacy(unittest.TestCase):
    def setUp(self):
        self.f = f = Fixture()
        self.addCleanup(f.close)
        f.set_time("2026-11-02T10:00:00+08:00")
        self.cid = f.child("项目")
        fields = dict(submission_id="sub", created_at=f.now.isoformat())
        self.question = dict(id="in", role="user", text="青松项目内部限额是6957元。", **fields)
        self.reply = dict(id="out", role="assistant", settled=True,
                          text="预算草稿，甲方第一期计划投入6957元。", **fields)

    def project(self, *rows, reset=False):
        self.f.store.apply_history("a", self.cid, rows, "cursor", reset=reset)
        self.f.drain()

    def assert_excluded(self):
        f = self.f
        with f.store.tx() as db:
            recall = memory.recall(db, "a", "之前的回答，预算草稿", f.now)
        state = f.cmd("brief", "", {"period": "week"})
        for name, data in (("memory", state["memories"]), ("recall", recall),
                           ("evidence", f.store.review("a", "2027")[0]), ("reports", state["briefs"])):
            with self.subTest(view=name):
                self.assertNotIn("6957", str(data))

    def test_early_settlement_is_visible_but_waits_for_the_user_before_learning(self):
        f = self.f
        f.engine.accept_native_result("a", self.cid, self.reply)
        f.drain()
        self.assertIn("6957", str(f.store.timeline("a", self.cid)))
        self.assert_excluded()
        f.restart()
        self.project(self.question, self.reply)
        self.project(self.question, self.reply, reset=True)
        self.assertCountEqual(["user", "assistant"], [m["role"] for m in f.state()["memories"]])
        self.assertIn("6957", f.cmd("brief", "", {"period": "week"})["briefs"][0]["text"])
        self.assertFalse(f.state()["items"])

    def test_do_not_remember_survives_reordering_reset_and_restart(self):
        f = self.f
        question = dict(self.question, text="不记这段，" + self.question["text"])
        self.project(self.reply, question)
        f.restart()
        self.project(question, self.reply, reset=True)
        self.assert_excluded()
        self.assertIn("6957", str(f.store.timeline("a", self.cid)))

    def test_unmatched_reply_cannot_borrow_a_submission_from_another_window(self):
        self.f.cmd("native_turn", self.f.child("另一个"), {"submission_id": "sub", "text": "独立的计划。"})
        self.project(self.reply, dict(self.reply, id="legacy", submission_id=None))
        self.assert_excluded()

    def test_raw_receipt_opt_out_survives_a_normalized_transcript_in_both_orders(self):
        f = self.f
        raw = {"submission_id":"sub", "text":"不记这段，"+self.question["text"]}
        for first in ("receipt", "history"):
            with self.subTest(first=first):
                self.cid = f.child(first)
                if first == "receipt":
                    f.cmd("native_turn",self.cid,raw)
                self.project(self.question,self.reply)
                if first == "history":
                    f.cmd("native_turn",self.cid,raw)
                f.restart()
                self.project(self.question,self.reply,reset=True)
                self.assert_excluded()

    def test_upgrade_quarantines_unbound_legacy_answers_and_retains_the_raw_chat(self):
        f = self.f
        f.store.assistant = None
        self.project(self.reply)
        with f.store.tx(True) as db:
            row = db.execute("SELECT id,created_at FROM records WHERE account='a' AND role='assistant'").fetchone()
            memory.ingest(db,"a",self.cid,row["id"],"assistant",self.reply["text"],row["created_at"])
        self.assertIn("6957",str(f.state()["memories"]))
        f.restart()
        f.drain()
        self.assert_excluded()
        self.assertIn("6957",str(f.store.timeline("a",self.cid)))

    def test_acknowledgements_do_not_fill_the_memory_list(self):
        f = self.f
        for reply in ("好的。","已收到："+self.question["text"]):
            f.send("项目", self.question["text"])
            f.engine.finish(f.engine.claim(),"completed",answer=reply)
        f.drain()
        self.assertFalse([m for m in f.state()["memories"] if m["role"]=="assistant"])

    def test_confirmed_native_receipt_can_arrive_after_a_reply(self):
        self.project(self.reply)
        self.f.cmd("native_turn", self.cid, {"submission_id": "sub", "text": self.question["text"]})
        self.f.drain()
        self.assertCountEqual(["user", "assistant"], [m["role"] for m in self.f.state()["memories"]])
        self.project(self.question, self.reply)
        self.assertEqual(len(self.f.state()["memories"]), 2)

    def test_forgetting_a_user_fact_removes_paraphrases_but_keeps_unrelated_reports(self):
        f = self.f
        f.send("研发", "我已完成音频组件交付。")
        f.drain()
        independent = f.cmd("brief", "", {"period": "week"})["briefs"][0]
        self.project(self.question, self.reply)
        f.cmd("brief", "", {"period": "week"})
        user = next(m for m in f.state()["memories"] if m["cid"] == self.cid and m["role"] == "user")
        f.cmd("forget", user["id"])
        f.restart()
        self.project(self.question, self.reply, reset=True)
        self.assert_excluded()
        self.assertIn(independent, f.state()["briefs"])

    def test_correction_does_not_let_a_paraphrase_restore_the_old_value(self):
        self.project(self.question, self.reply)
        user = next(m for m in self.f.state()["memories"] if m["role"] == "user")
        self.f.cmd("correct", user["id"], {"text": "青松项目限额是8200元。"})
        self.assert_excluded()
        self.assertIn("8200", str(self.f.state()["memories"]))

    def test_deleted_input_invalidates_its_answer_even_when_answer_row_survives(self):
        self.project(self.question, self.reply)
        self.project(self.reply, reset=True)
        self.assert_excluded()

    def test_real_product_result_in_brief_is_linked_to_its_origin(self):
        f = self.f
        f.send("项目", self.question["text"])
        f.engine.finish(f.engine.claim(), "completed", answer=self.reply["text"])
        f.drain()
        self.assertIn("6957", f.cmd("brief", "", {"period": "week"})["briefs"][0]["text"])
        user = next(m for m in f.state()["memories"] if m["role"] == "user")
        f.cmd("forget", user["id"])
        f.restart()
        f.drain()
        self.assert_excluded()
