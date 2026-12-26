"""Security and dispatch contracts for the opt-in runtime plugin."""
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from deploy import native_tools
from deploy.security.native_profile import config_source, runtime_tool_config
from security.tool_protocol import NATIVE_TOOLS, schemas, validate
from security.model_proxy import _validated_body
from security.native_settings import Settings


class PluginTest(unittest.TestCase):
    def test_proxy_only_takes_reviewed_definitions(self):
        base={"allowed_tools":["pa_read_file"]}
        opts=runtime_tool_config(base)
        self.assertEqual(base,{"allowed_tools":["pa_read_file"]})
        payload={"model":"test","messages":[{"role":"user","content":"read"}],"tools":schemas(NATIVE_TOOLS)}
        _validated_body(payload,"test",allowed_tools=opts["allowed_tools"])
        with self.assertRaises(ValueError):
            _validated_body(payload,"test",allowed_tools=base["allowed_tools"])
        payload["tools"][0]["function"]["description"]="invoke another action"
        with self.assertRaises(ValueError):
            _validated_body(payload,"test",allowed_tools=opts["allowed_tools"])
        with self.assertRaises(ValueError):
            config_source(b"unreviewed")

    def test_no_authority_to_confirm_or_substitute(self):
        owner=native_tools.NativePlugin()
        for action in ["approve","cron_create","send","memory_list","http"]:
            with self.assertRaises(ValueError):
                validate("pa_workspace",{"action":action,"params":"{}"},NATIVE_TOOLS)
        with patch.object(native_tools,"_in_profile") as target, patch.object(native_tools,"call") as request:
            request.return_value={"approved":True,"scope":"memory_list"}
            args={"action":"history","params":json.dumps({"query":"notes"})}
            handler=owner.handler("pa_organize")
            handler(args,session_id="s1")
            target.assert_not_called()
            request.return_value={"approved":True,"scope":"history"}
            target.return_value={"matches":[]}
            self.assertEqual(json.loads(handler(args,session_id="s1")),{"matches":[]})
            target.assert_called_once_with("history",{"query":"notes"})
            self.assertIn("error",handler(args,session_id=""))
            self.assertIn("error",handler(dict(args,params='{"a":1,"a":2}'),session_id="s1"))
            self.assertEqual(request.call_count,2)

    def test_disabled_skills_never_read_disk(self):
        with tempfile.TemporaryDirectory() as td:
            settings=Settings(Path(td))
            owner=native_tools.NativePlugin(settings=settings.path)
            with patch.object(native_tools,"_skills",return_value={"skills":[]}) as read:
                self.assertEqual(owner.invoke("pa_skills",{"name":"*"},"s"),{"skills":[]})
                settings("PUT","tools/toolsets/skills",{},{"enabled":False})
                self.assertIn("error",owner.invoke("pa_skills",{"name":"*"},"s"))
                self.assertEqual(read.call_count,1)

    def test_registered_and_secret_filtered(self):
        registry={}
        native_tools.register_native(lambda **row:registry.update({row["name"]:row}))
        self.assertEqual(set(registry),set(NATIVE_TOOLS))
        self.assertEqual({row["toolset"] for row in registry.values()},{"pa_safe"})
        with patch.object(native_tools,"call",return_value={"result":"sk-"+"X"*30}):
            text=registry["pa_workspace"]["handler"]({"action":"list","params":"{}"},session_id="test")
            self.assertNotIn("XXXX",text)
