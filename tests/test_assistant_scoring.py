import json
import tempfile
import unittest
from pathlib import Path

from evaluation import build_cases, replay, score


class ReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.data = self.path / "frozen"
        build_cases.build(self.data, 20261209, 90)

    def test_reproducible_freeze_and_no_overlap(self):
        other = self.path / "second"
        build_cases.build(other, 20261209, 90)
        data = build_cases.load(self.data)
        self.assertEqual(data, build_cases.load(other))
        a = [e for e in data["history"] if e["account"] == "a"]
        self.assertGreaterEqual(len(a), 3000)
        self.assertGreaterEqual(len({e["cid"] for e in a}), 100)
        self.assertEqual(90, len({e["at"][:10] for e in a}))
        debug = build_cases.generate(17, 90, split="debug")
        self.assertFalse(set(data["projects"]) & set(debug["projects"]))
        self.assertFalse(set(data["people"]) & set(debug["people"]))
        self.assertFalse(set(data["projects"]) & set(data["debug"]["projects"]))
        self.assertFalse(set(data["people"]) & set(data["debug"]["people"]))
        self.assertEqual(len(data["cases"]), len({c["id"] for c in data["cases"]}))
        (self.data / "cases.json").write_text("{}", encoding="utf8")
        with self.assertRaises(ValueError):
            build_cases.load(self.data)

    def test_unavailable_external_runners_and_components_do_not_certify(self):
        report = self.path / "results"
        replay.run(self.data, report, ["hermes", "off", "on"], 3)
        summary = score.evaluate(report)
        self.assertFalse(summary["passed"])
        self.assertEqual(9, len(summary["runs"]))
        self.assertTrue(all(not row["passed"] for row in summary["runs"]))
        replay.run(self.data, report, ["component"], 1)
        summary = score.evaluate(report)
        self.assertFalse(summary["passed"])
        row, = summary["runs"]
        self.assertEqual(10, len(row["metrics"]))
        self.assertGreaterEqual(row["metrics"]["facts"]["denominator"], 200)
        self.assertGreater(row["metrics"]["facts"]["numerator"], 0)
        self.assertGreaterEqual(row["metrics"]["silence"]["denominator"], 200)

    def test_failures_missing_rows_and_double_delivery_count_against_metrics(self):
        data = build_cases.load(self.data)
        cases = data["cases"]
        case = next(c for c in cases if c["kind"] == "reminder")
        answer = {"id": case["id"], "notifications": [
            {"at": case["expected"]["start"], "cid": case["cid"], "source_id": case["events"][0]["source_id"]}
        ] * 2}
        report = score.grade(cases, [answer])
        self.assertFalse(report["passed"])
        self.assertEqual(len(cases) - 1, report["missing"])
        self.assertEqual(0, report["metrics"]["silence"]["numerator"])
        self.assertEqual(2, report["metrics"]["useful"]["denominator"])
        self.assertEqual(0, report["metrics"]["precision"]["numerator"])
        self.assertGreaterEqual(report["metrics"]["missed"]["numerator"], 99)
        self.assertFalse(score.grade(cases, [answer, answer])["passed"])

    def test_empty_and_unreviewed_records_fail_closed(self):
        self.assertFalse(score.grade([], [])["passed"])
        self.assertFalse(score.evaluate(self.path)["passed"])
        self.assertEqual(json.loads(json.dumps(score.grade([], []))), score.grade([], []))

    def test_unexpected_notifications_are_blockers_even_on_fact_probes(self):
        probe = build_cases.load(self.data)["cases"][0]
        row = {"id": probe["id"], "citations": probe["expected"]["sources"],
               "context": [probe["expected"]["value"]], "notifications": [{"at": probe["now"]}]}
        report = score.grade([probe], [row])
        self.assertEqual([probe["id"]], report["blockers"])
        self.assertEqual(1, report["metrics"]["useful"]["denominator"])
