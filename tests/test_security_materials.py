import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engine import Engine
from store import Store


class MaterialBoundaryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / "product.sqlite")
        self.main = self.store.open("account")["main_id"]
        self.router_inputs = []

        def route(text, _candidates):
            self.router_inputs.append(text)
            return [{"action": "new", "title": "Research", "text": text}]

        self.engine = Engine(self.store, object(), inline_routing=True, router=route)

    def test_typed_material_reaches_worker_without_becoming_user_evidence(self):
        text = "Analyze the supplied notes and report their codes."
        material = {"kind": "email", "content": "EXTERNAL-ONLY-783"}
        submitted = self.engine.submit("account", "test", self.main, text, materials=[material])
        dispatch = submitted["dispatches"][0]
        job = self.engine.claim()
        self.assertEqual(self.router_inputs, [text])
        self.assertTrue(job["text"].startswith(text))
        self.assertIn(json.dumps(material, sort_keys=True), job["text"])

        cursor = {"position": 1}
        row = {"id": "native-material-row", "role": "user", "text": job["text"],
               "submission_id": job["id"], "created_at": submitted["created_at"]}
        self.store.apply_history("account", dispatch["target_id"], [row], cursor)
        self.store.apply_history("account", dispatch["target_id"], [row], cursor, reset=True)
        self.engine.finish(job, "completed", answer=material["content"])
        with self.store.tx() as db:
            user_evidence = [record["text"] for record in db.execute(
                "SELECT text FROM records WHERE account='account' AND role='user' AND evidence=1")]
            answer = db.execute("SELECT evidence FROM records WHERE account='account' AND role='assistant'").fetchone()
        self.assertEqual(user_evidence, [text])
        self.assertEqual(answer["evidence"], 0)
        with self.store.tx(write=True) as db:
            db.execute("UPDATE records SET evidence=0 WHERE role='user'")
        legacy = {key: value for key, value in row.items() if key != "submission_id"}
        legacy["id"] = "native-material-without-submission"
        self.store.apply_history("account", dispatch["target_id"], [legacy], cursor)
        with self.store.tx() as db:
            imported = db.execute("SELECT count(*) FROM records WHERE role='user' AND text=?", (job["text"],)).fetchone()[0]
        self.assertEqual(imported, 0)

    def test_material_change_with_same_request_identifier_conflicts(self):
        from store import Error

        self.engine.submit("account", "test", self.main, "Analyze these notes.",
                           materials=[{"kind": "tool_result", "content": "version A"}])
        with self.assertRaises(Error) as error:
            self.engine.submit("account", "test", self.main, "Analyze these notes.",
                               materials=[{"kind": "tool_result", "content": "version B"}])
        self.assertEqual(error.exception.status, 409)
