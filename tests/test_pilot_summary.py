from copy import deepcopy
from datetime import date
import unittest

from evaluation.pilot import summarize


START = "2026-12-10"
DAY_14 = date.fromisoformat("2026-12-23")


def ledger():
    matters = [dict(kind="matter", id=f"m{i}", date=START,
                    domain="life" if i < 2 else "work", cross_session=i < 3,
                    rescheduled_or_cancelled=i < 2, waiting=i < 2) for i in range(10)]
    help_events = [dict(kind="help", id=f"h{i}", date=START,
                        rating="helpful" if i < 4 else "unhelpful", rated_on=START)
                   for i in range(5)]
    materials = [dict(kind="material", id=f"p{i}", date=START,
                      rating="minor_changes", rated_on=START,
                      saved_steps=["organize"]) for i in range(3)]
    return dict(start_date=START, evidence_kind="live", observations=matters + help_events + materials)


class PilotSummary(unittest.TestCase):
    def test_real_window_requires_14_full_calendar_days(self):
        source = ledger()
        early = summarize(source, date.fromisoformat("2026-12-22"))
        self.assertEqual(early["first_14_days"]["days"], 13)
        self.assertFalse(early["ready_for_review"])
        self.assertTrue(summarize(source, DAY_14)["ready_for_review"])
        source["evidence_kind"] = "synthetic"
        self.assertFalse(summarize(source, DAY_14)["ready_for_review"])

    def test_extension_cannot_rewrite_first_two_weeks(self):
        source = ledger()
        source["observations"][10]["rated_on"] = "2026-12-24"
        report = summarize(source, date.fromisoformat("2026-12-24"))
        self.assertEqual(report["first_14_days"]["counts"]["rated_help"], 4)
        self.assertIn("rated_help", report["first_14_days"]["pending"])
        self.assertTrue(report["ready_for_review"])
        self.assertEqual(report["through_last_completed_day"]["counts"]["rated_help"], 5)

    def test_exactly_half_rated_and_blockers_prevent_readiness(self):
        source = ledger()
        source["observations"].extend(dict(kind="help", id=f"u{i}", date=START) for i in range(5))
        source["observations"].extend([
            dict(kind="incident", id="i1", date=START, severity="missed"),
            dict(kind="incident", id="i2", date=START, severity="blocking",
                 follow_up_on=START, follow_up_ref="review-22"),
        ])
        report = summarize(source, DAY_14)
        window = report["first_14_days"]
        self.assertIn("rating_coverage", window["pending"])
        self.assertEqual(window["incidents_needing_follow_up"], ["i1"])
        self.assertEqual(window["blocking_incidents"], ["i2"])
        self.assertFalse(report["ready_for_review"])

    def test_matter_updates_do_not_count_as_new_and_duplicate_ratings_rejected(self):
        source = ledger()
        more = deepcopy(source["observations"][0])
        more.update(date="2026-12-11", waiting=False)
        source["observations"].append(more)
        self.assertEqual(summarize(source, DAY_14)["first_14_days"]["counts"]["matters"], 10)
        source["observations"].append(deepcopy(source["observations"][10]))
        with self.assertRaises(ValueError):
            summarize(source, DAY_14)


if __name__ == "__main__":
    unittest.main()
