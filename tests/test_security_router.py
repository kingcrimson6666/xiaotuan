import json
import os
import unittest
from unittest.mock import MagicMock, patch

from intelligence import _configured_model, route
from security.model_bridge import configure_router_environment


class ProtectedRouter(unittest.TestCase):
    def test_router_uses_only_the_configured_unix_inference_endpoint(self):
        text = "整理明天会议的材料"
        reply = {"choices": [{"message": {"content": json.dumps({"parts": [
            {"action": "new", "text": text, "title": "会议材料"}
        ]})}}]}
        with patch.dict(os.environ, {"PA_ROUTER_URL": "https://model.example/v1/chat/completions",
                                     "PA_ROUTER_API_KEY": "synthetic-legacy-key"}), \
                patch("security.model_bridge.ModelUnixConnection") as connector, \
                patch("urllib.request.urlopen") as direct:
            configure_router_environment({"socket": "/run/xt-model.sock", "model": "synthetic-model"}, os.environ)
            connection = connector.return_value
            result = MagicMock(status=200)
            result.read.return_value = json.dumps(reply).encode()
            connection.getresponse.return_value = result
            result = _configured_model(text, [])
            self.assertEqual(result["parts"][0]["action"], "new")
            connector.assert_called_once_with("/run/xt-model.sock")
            self.assertEqual(connection.request.call_args.args[3], {"Content-Type": "application/json"})
            direct.assert_not_called()
            self.assertNotIn("PA_ROUTER_API_KEY", os.environ)

    def test_slow_private_router_finishes_once_and_preserves_text_on_timeout(self):
        text = "为社区读书会构思一个简短的名称"
        plan = {"parts": [{"text": text, "action": "new", "title": "社区读书会"}]}
        with patch.dict(os.environ, {"PA_ROUTER_SOCKET": "/run/fixture.sock", "PA_ROUTER_MODEL": "fixture"}), \
                patch("security.model_bridge.ModelUnixConnection") as connector:
            connection = connector.return_value
            reply = MagicMock(status=200)
            reply.read.return_value = json.dumps({"choices": [{"message": {"content": json.dumps(plan)}}]}).encode()
            def after_policy_review():
                if connection.timeout < 7:
                    raise TimeoutError()
                return reply
            connection.getresponse.side_effect = after_policy_review
            self.assertEqual(route(text, []), plan["parts"])
            self.assertLessEqual(connection.timeout, 15)
            self.assertEqual(connection.request.call_count, 1)
            connection.getresponse.side_effect = TimeoutError("private example")
            with self.assertLogs("intelligence", level="WARNING") as logs:
                fallback = route(text, [])
            self.assertEqual((fallback[0]["action"], fallback[0]["text"]), ("clarify", text))
            self.assertEqual(connection.request.call_count, 2)
            self.assertNotIn("private example", str(logs.output))
            self.assertNotIn(text, str(logs.output))

    def test_missing_stage3_model_configuration_removes_legacy_direct_access(self):
        env = {"PA_ROUTER_URL": "https://model.example/v1/chat/completions",
               "PA_ROUTER_MODEL": "test", "PA_ROUTER_API_KEY": "synthetic", "OTHER": "keep"}
        configure_router_environment(None, env)
        self.assertEqual(env, {"OTHER": "keep"})
