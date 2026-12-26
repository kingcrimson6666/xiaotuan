import copy
import unittest
from pathlib import Path

import server
from deploy.security import runtime_profile as profile
from deploy.security import workspace_units as ws
from deploy.security.native_profile import runtime_tool_config
from security.tool_protocol import CATALOG, NATIVE_TOOLS


class WorkspaceInstallTests(unittest.TestCase):
    def setUp(self):
        self.deployment = ws.Deployment(ws.VM/"workspace-0123456789ab","user-a",991,981,992,993,983,994)
        self.config={"security":{"enabled":True,"router":{"model":"x"},"socket":"authority",
                                 "device_tokens":[{"account":"user-a"}],"native_relays":{"user-a":{}}},
                     "accounts":{"user-a":{"gateway_transport":{"broker_socket":"a"}},
                                 "user-b":{"assistant":True}}}

    def test_account_opt_in_is_narrow(self):
        server.enable_managed_tools(self.config,"user-a")
        self.assertTrue(self.config["accounts"]["user-a"]["safe_tools"])
        self.assertNotIn("safe_tools",self.config["accounts"]["user-b"])
        for field in ("enabled","router","socket","native_relays","device_tokens"):
            cfg=copy.deepcopy(self.config)
            cfg["security"].pop(field)
            with self.assertRaises(ValueError):
                server.enable_managed_tools(cfg,"user-a")
        with self.assertRaises(ValueError):
            server.enable_managed_tools(self.config,"user-b")

    def test_derived_profile_matches_tool_catalogue(self):
        base = {"allowed_tools": list(profile.NAMES)}
        managed = runtime_tool_config(base)
        self.assertEqual(set(profile.NAMES), set(CATALOG) - {"pa_probe"} - set(NATIVE_TOOLS))
        self.assertTrue(set(profile.NAMES).isdisjoint(NATIVE_TOOLS))
        self.assertEqual(managed["allowed_tools"], [*profile.NAMES, *NATIVE_TOOLS])
        self.assertEqual(set(managed["allowed_tools"]), set(CATALOG) - {"pa_probe"})
        self.assertEqual(base["allowed_tools"], list(profile.NAMES))
        with self.assertRaises(ValueError):
            profile.registry_source(b"unknown upstream version")
        if (profile.HERMES/"tools/registry.py").is_file():
            code=profile.registry_source((profile.HERMES/"tools/registry.py").read_bytes())
            self.assertIn("_TOOL_MODULES: tuple[str, ...] = ()",code)
            self.assertIn("toolset != 'pa_safe'",code)
            managed_code=profile.registry_source((profile.HERMES/"tools/registry.py").read_bytes(), owner_tools=True)
            for name in NATIVE_TOOLS:
                self.assertNotIn(repr(name), code)
                self.assertIn(repr(name), managed_code)

    def test_only_vault_has_key_and_only_network_has_egress(self):
        for role in ws.ROLES:
            with self.subTest(role=role):
                text=self.deployment.worker(role,reader=2234,vault=2235)
                self.assertEqual("LoadCredential=model_key:" in text,role=="vault")
                self.assertEqual("PrivateNetwork=yes" not in text,role=="network")
                self.assertEqual(" AF_INET" in text,role=="network")
                self.assertIn("ProtectSystem=strict", text)
                self.assertIn("NoNewPrivileges=yes",text)
                self.assertNotIn("--no-sandbox",text)
                self.assertNotIn("outlook",text)
        with self.assertRaises(ValueError):
            self.deployment.worker("network",reader=222,vault=222)
        with self.assertRaises(ValueError):
            self.deployment.worker("browser")
        with self.assertRaises(ValueError):
            ws.Deployment(Path("/tmp"),"u",1,2,3,4,5,6)

    def test_active_boundary_must_be_preserved(self):
        auth="ExecStart=/usr/bin/python3 -B -m security.ipc --database db --source-fence fence --source-socket socket"
        data=self.deployment.override(ws.AUTH,auth)
        self.assertIn(auth+" --tool-socket /run/pa-safe-tools/invoke.sock",data)
        self.assertIn("--runtime-account user-a",data)
        self.assertNotIn("--outlook",data)
        with self.assertRaises(ValueError):
            self.deployment.override(ws.AUTH,auth.partition(" --source-fence")[0])
        with self.assertRaises(ValueError):
            self.deployment.override(ws.RELAY,"ExecStart=/bin/true")
        with self.assertRaises(ValueError):
            self.deployment.override("other",auth)

    def test_reference_units_accept_the_workspace_overlay(self):
        folder = Path(ws.__file__).parent
        for name in (ws.RUNTIME, ws.BROKER, ws.TRANSPORT, ws.RELAY, ws.PROXY):
            with self.subTest(unit=name):
                template = (folder / f"{name}.service").read_text(encoding="utf-8")
                unit = self.deployment.override(name, template)
                self.assertIn(f"BindReadOnlyPaths={self.deployment.source}:{ws.APP}", unit)
                if name == ws.RELAY:
                    self.assertIn("--account user-a ", unit)
                    self.assertNotIn("${XT_OWNER_ID}", unit)
                if name == ws.PROXY:
                    self.assertIn(f"--config {self.deployment.release}/model.json ", unit)
                if name == ws.RUNTIME:
                    self.assertIn(f"{ws.RUN}/memory.sock", unit)

    def test_relay_refuses_unrelated_or_ambiguous_account(self):
        folder = Path(ws.__file__).parent
        template = (folder / f"{ws.RELAY}.service").read_text(encoding="utf-8")
        for replacement in ("user-b", "user-a --account user-b", "${OTHER}"):
            with self.subTest(replacement=replacement), self.assertRaises(ValueError):
                self.deployment.override(ws.RELAY, template.replace("${XT_OWNER_ID}", replacement))

    def test_proxy_and_runtime_mounts(self):
        proxy=("ExecStart=/usr/bin/python3 -B -m security.model_proxy --config /etc/xiaotuan/model.json "
               "--socket-path /run/xiaotuan/model.sock")
        text=self.deployment.override(ws.PROXY,proxy)
        self.assertIn("LoadCredential=\n", text)
        self.assertIn("RestrictAddressFamilies=AF_UNIX",text)
        self.assertIn("--vault-socket /run/pa-ws-vault/op.sock",text)
        self.assertNotIn("model.key",text)
        run=self.deployment.override(ws.RUNTIME,"ExecStart=/bin/hermes\nBindReadOnlyPaths="+ws.MOUNTS+" "+str(ws.APP))
        for path in ("memory.sock","/run/pa-safe-tools","profile/registry.py","/plugins"):
            self.assertIn(path,run)
        for path in ("model.key","authority.sock","proxy.sock","/run/pa-ws-"):
            self.assertNotIn(path,run)
