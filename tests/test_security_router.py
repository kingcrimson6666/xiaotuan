import json
import os
import unittest
from unittest.mock import MagicMock, patch

from intelligence import _configured_model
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
            configure_router_environment({"socket": "/run/stage3-model.sock", "model": "synthetic-model"}, os.environ)
            connection = connector.return_value
            result = MagicMock(status=200)
            result.read.return_value = json.dumps(reply).encode()
            connection.getresponse.return_value = result
            result = _configured_model(text, [])
            self.assertEqual(result["parts"][0]["action"], "new")
            connector.assert_called_once_with("/run/stage3-model.sock")
            self.assertEqual(connection.request.call_args.args[3], {"Content-Type": "application/json"})
            direct.assert_not_called()
            self.assertNotIn("PA_ROUTER_API_KEY", os.environ)

    def test_missing_stage3_model_configuration_removes_legacy_direct_access(self):
        env = {"PA_ROUTER_URL": "https://model.example/v1/chat/completions",
               "PA_ROUTER_MODEL": "test", "PA_ROUTER_API_KEY": "synthetic", "OTHER": "keep"}
        configure_router_environment(None, env)
        self.assertEqual(env, {"OTHER": "keep"})
