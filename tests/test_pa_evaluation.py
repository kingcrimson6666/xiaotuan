"""Offline metrics are meaningful only if dates, source IDs and abstentions stay separate."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from evaluation import proactive_replay, session_retrieval as replay


def fixture():
    return dict(question_id="case", question_type="multi-session",
                question_date="2026/11/15 (Sun) 10:31", question="青川项目的负责人是谁？",
                haystack_dates=["2026/11/15 (Sun) 10:30", "2026/11/15 (Sun) 10:32"],
                haystack_session_ids=["first-private-label", "second-private-label"],
                answer_session_ids=["first-private-label", "second-private-label"],
                haystack_sessions=[
                    [dict(role="user", content="青川项目的负责人是小王。", has_answer=True)],
                    [dict(role="user", content="青川项目的负责人改为小张。", has_answer=True)]
                ])


class ReplayTests(unittest.TestCase):
    def test_small_chunks_bom_duplicate_rows_and_malformed_tail(self):
        item = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.json"
            path.write_text("    " + json.dumps([item, item], ensure_ascii=False, indent=2), encoding="utf-8-sig")
            self.assertEqual(list(replay.rows(path, chunk_size=7)), [item, item])
            for wrong in ("", "{}", "[{}", "[{},]", "[{}] []", "[ {} {} ]", "[null]"):
                with self.subTest(document=wrong):
                    path.write_text(wrong, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        list(replay.rows(path, chunk_size=1))

    def test_future_evidence_never_enters_the_ledger_or_changes_the_denominator(self):
        item = fixture()
        ingest = replay.memory.ingest
        with patch.object(replay.memory, "ingest", wraps=ingest) as spy:
            group, counts, _ = replay.measure(item, None)
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(spy.call_args.args[2:4], ("0", "0/0"))
        self.assertEqual(group, "multi-session")
        self.assertEqual(counts, dict(total=1, empty=0, available=1, all_available5=0,
                                      hit1=1, hit5=1, all5=0, marked_turn=1))
        item["question_date"] = "2026/11/15 (Sun) 10:29"
        _, counts, _ = replay.measure(item, None)
        self.assertEqual((counts["total"], counts["available"], counts["hit5"]), (1, 0, 0))

    def test_session_hit_is_not_answer_evidence(self):
        item = fixture()
        item["haystack_sessions"][0][0]["has_answer"] = False
        _, counts, _ = replay.measure(item, None)
        self.assertEqual((counts["hit5"], counts["marked_turn"]), (1, 0))
        item["question_id"] += "_abs"
        group, counts, _ = replay.measure(item, None)
        self.assertEqual((group, counts), ("insufficient", dict(total=1, empty=0)))
        item["haystack_session_ids"].pop()
        with self.assertRaises(ValueError):
            replay.measure(item, None)

    def test_two_week_inbox_against_independent_schedule(self):
        result = proactive_replay.run()
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["matched"], result["restarts"], result["expected"]), (33, 14, 33))
