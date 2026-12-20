"""Exercise admission and actual session creation with separate histories per wording."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from evaluate import evaluate
from engine import Engine
from store import Store

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@patch.dict("os.environ", PA_ROUTER_MODEL="", PA_ROUTER_URL="", PA_ROUTER_SOCKET="", PA_ROUTER_API_KEY="")
class RoutingParaphrases(unittest.TestCase):
    def test_frozen_offline_decisions(self):
        report = evaluate(FIXTURES / "semantic-holdout.tsv", strict=True)
        self.assertEqual(report["count"], 60)
        self.assertTrue(report["passed"], report["failures"])

    def test_destinations(self):
        lines = (FIXTURES / "routing-paraphrases.tsv").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 27)
        for line in lines:
            expected, topic, text = line.split("\t")
            with self.subTest(topic=topic, text=text), tempfile.TemporaryDirectory() as tmp:
                store = Store(Path(tmp) / "workspace.db")
                main = store.open("test")["main_id"]
                budget = store.create("test", "预算评审")["id"]
                store.create("test", "读书笔记")
                before = {c["id"] for c in store.open("test")["conversations"]}
                engine = Engine(store, None, inline_routing=True)
                request = engine.submit("test", "probe", main, text)
                dispatch, = request["dispatches"]
                self.assertEqual(dispatch["action"], expected)
                added = {c["id"] for c in store.open("test")["conversations"]} - before
                target = dispatch["target_id"]
                if expected in ("new","direct","summary"):
                    self.assertEqual(added, {target})
                    if expected in ("direct","summary"):
                        with store.tx() as db:
                            self.assertEqual(store.conv(db,"test",target)["purpose"],
                                             "other" if expected=="direct" else "review")
                else:
                    self.assertFalse(added)
                    self.assertEqual(target,budget)
                timeline = store.timeline("test", target)["items"]
                self.assertTrue(any(r["text"] == text and r["role"] == "user" for r in timeline))
