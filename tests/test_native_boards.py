"""Drive the signed Kanban contract without opening a server or starting a worker."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from security.native_control import ControlDenied, http_target
from security.native_boards import Boards, FIELDS, PREFIX, READS, validate


class NativeKanban(unittest.TestCase):
    def test_action_manifest_and_dashboard_agree(self):
        for method, route in list(FIELDS) + [("GET", r) for r in READS]:
            path = PREFIX + route.replace(":id", "t_2a")
            obj = {"path": "/api/" + path, "verb": method, "body": None}
            with self.subTest(path=path, method=method):
                name, query, _, approval = http_target(obj)
                self.assertEqual(approval, method != "GET")
                self.assertEqual(validate(method, name, query, None)[:2], [method, path[len(PREFIX):]])
        for suffix in ("dispatch", "estimate", "boards/import", "tasks/t_id/reassign", "orchestration"):
            with self.assertRaises(ControlDenied):
                http_target({"path": "/api/" + PREFIX + suffix, "verb": "POST", "body": {}})

    def test_management_does_not_delegate_execution_or_use_a_path(self):
        for verb, route, query, body in [
            ("POST", "tasks", {}, {"workspace_kind": "worktree"}),
            ("POST", "tasks", {}, {"workspace_path": "/workspace"}),
            ("POST", "tasks", {}, {"assignee": "external"}),
            ("POST", "tasks", {}, {"goal_mode": True}),
            ("POST", "tasks", {}, {"model_override": "example"}),
            ("POST", "boards", {}, {"slug": "a", "default_workdir": "/tmp"}),
            ("DELETE", "boards/demo", {"delete": "true"}, {}),
            ("PATCH", "tasks/t_1", {}, {"status": "running"}),
            ("GET", "tasks/t_1", {"board": "../default"}, None),
            ("GET", "board", {"profile": "second"}, None),
            ("GET", "tasks/t/log", {"tail": "199999"}, None),
        ]:
            with self.subTest(route=route, body=body), self.assertRaises(ValueError):
                validate(verb, PREFIX + route, query, body)

    def test_workspace_separation_and_no_process_for_local_metadata(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, XT_BOARDS_SOURCE="", XT_BOARDS_PYTHON=""):
            client = Boards(Path(folder))
            self.assertEqual(client("GET", PREFIX + "orchestration", {}, None)[1]["auto_decompose"], False)
            self.assertEqual(client("GET", PREFIX + "board", {}, None)[0], 503)
            self.assertEqual(client("POST", PREFIX + "dispatch", {}, {})[0], 403)
            self.assertFalse(client.root.exists())

    def test_full_desktop_payload(self):
        data = {"title": "Review", "priority": 2, "body": "Notes", "assignee": "",
                "workspace_kind": "scratch", "triage": True, "goal_mode": False}
        method, path, params, result = validate("POST", PREFIX + "tasks", {"profile": "default", "board": "todo"}, data)
        self.assertEqual((method, path, params), ("POST", "tasks", {"board": "todo"}))
        self.assertNotIn("goal_mode", result)
        self.assertEqual(result["title"], "Review")
