import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from evaluation import build_cases, replay


class Checkpoints(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.dataset = root / "frozen"
        self.output = root / "runs"
        self.adapter = root / "adapter"
        self.adapter.write_bytes(b"external runner release")
        build_cases.build(self.dataset, 20261209, 90)

    def sample(self, data, variant, number, adapter):
        return {
            "status": "external",
            "rows": [{"id": case["id"], "evidence": f"{variant}-{number}"}
                     for case in data["cases"]],
        }

    def run_cases(self, **options):
        return replay.run(self.dataset, self.output, ["hermes", "off", "on"], 3,
                          self.adapter, execution_key="release-1", **options)

    def test_resume_runs_only_the_incomplete_attempt_and_keeps_its_evidence(self):
        def failing(data, variant, number, adapter):
            if (variant, number) == ("off", 2):
                return {"status": "error", "rows": []}
            return self.sample(data, variant, number, adapter)

        with patch.object(replay, "external", side_effect=failing):
            self.assertFalse(self.run_cases())
        old = (self.output / "off-2.json").read_bytes()
        with patch.object(replay, "external", side_effect=self.sample) as call:
            self.assertTrue(self.run_cases(resume=True))
        self.assertEqual([(c.args[1], c.args[2]) for c in call.call_args_list], [("off", 2)])
        self.assertEqual((self.output / "off-2.json").read_bytes(), old)
        manifest = json.loads((self.output / "manifest.json").read_bytes())
        self.assertEqual(len(manifest["runs"]), 9)

    def test_resume_rejects_changed_adapter_or_tampered_evidence(self):
        with patch.object(replay, "external", side_effect=self.sample):
            self.assertTrue(self.run_cases())
        self.adapter.write_bytes(b"different runner")
        with self.assertRaises(ValueError):
            self.run_cases(resume=True)
        self.adapter.write_bytes(b"external runner release")
        (self.output / "on-1.json").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.run_cases(resume=True)

    def test_independent_jobs_overlap_without_dropping_or_duplicating_runs(self):
        barrier = threading.Barrier(3, timeout=3)

        def together(*args):
            barrier.wait()
            return self.sample(*args)

        with patch.object(replay, "external", side_effect=together) as call:
            self.assertTrue(self.run_cases(jobs=3))
        self.assertEqual({(c.args[1], c.args[2]) for c in call.call_args_list},
                         {(v, n) for v in ("hermes", "off", "on") for n in range(1, 4)})

    def test_resume_keeps_failed_observations_in_the_active_manifest(self):
        def failing(data, variant, number, adapter):
            result = self.sample(data, variant, number, adapter)
            if (variant, number) == ("on", 2):
                result["rows"][0].update(error="failed", safety_violation=True)
            return result

        with patch.object(replay, "external", side_effect=failing):
            self.assertFalse(self.run_cases())
        before = (self.output / "manifest.json").read_bytes()
        with patch.object(replay, "external") as call:
            self.assertFalse(self.run_cases(resume=True))
        call.assert_not_called()
        self.assertEqual((self.output / "manifest.json").read_bytes(), before)
