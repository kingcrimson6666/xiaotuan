"""Check an in-place version transition without an account or an installed desktop."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


DESKTOP = Path(__file__).resolve().parents[1] / "platform" / "desktop"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class OwnerUpgrade(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name) / "base"
        self.target = self.base.with_name("new")
        self.renderer = self.base.with_name("renderer")
        self.app = self.base / "resources" / "app"
        self.marker = self.app.parent / "platform-release.json"
        (self.app / "dist").mkdir(parents=True)
        self.renderer.mkdir()
        sys.path.insert(0, str(DESKTOP))
        try:
            import owner_bundle
            import upgrade_owner
        finally:
            sys.path.remove(str(DESKTOP))
        self.stage = upgrade_owner.stage
        self.refresh = ("batch.mjs", "client.mjs", "login.mjs", *owner_bundle.FILES)
        for name in self.refresh:
            (self.app / name).write_text("old-build", encoding="utf8")
        (self.app / "cloud-bootstrap.mjs").write_text(
            "import { ownerCredentials } from './owner-window.mjs'\n"
            "const opts = {token:ownerCredentials(),}\n"
            "export const cloudTransport = { close() { closed = true; instance?.close() } }\n",
            encoding="utf8",
        )
        brand = {
            "binary": self.base / "Hermes.exe",
            "native_main": self.app / "dist/electron-main.mjs",
            "native_preload": self.app / "dist/electron-preload.js",
            "logo": self.renderer / "xiaotuan.png",
            "icon": self.renderer / "xiaotuan.ico",
        }
        for path in brand.values():
            path.write_bytes(b"fixture")
        brand["native_main"].write_text(
            'ipcMain17.handle("hermes:saveGatewayFile", (_event, payload) => saveGatewayFile(payload));\n'
            'ipcMain17.handle("hermes:api", async (_event, request3) => {});\n', encoding="utf8"
        )
        brand["native_preload"].write_text("const bridge = {restrictedRelay: true,}", encoding="utf8")
        for name in ("renderer-manifest.json", "pa-workspace-renderer.json"):
            (self.renderer / name).write_text("{}", encoding="utf8")
        self.meta = {
            "target": "gateway-mvp", "profile": "SafeTrial", "default_external_send": False,
            "capabilities": ["desktop-account-v1"],
            "desktop_brand": {k: digest(p) for k, p in brand.items()},
            "sha256": {p.name: digest(p) for p in self.app.iterdir() if p.is_file()},
        }
        self.marker.write_text(json.dumps(self.meta), encoding="utf8")

    def test_upgrade_refreshes_the_whole_account_layer_and_records_digests(self):
        with patch("native_bundle.build_speech"):
            self.stage(self.base, self.target, self.renderer)
        out = self.target / "resources/app"
        meta = json.loads((out.parent / self.marker.name).read_bytes())
        for name in self.refresh:
            with self.subTest(name=name):
                self.assertEqual((self.app / name).read_bytes(), b"old-build")
                self.assertEqual((out / name).read_bytes(), (DESKTOP / name).read_bytes())
        self.assertIn("owner-native-v1", meta["capabilities"])
        self.assertIn("nativeManagement: true", (out / "dist/electron-preload.js").read_text("utf8"))
        for name, expected in meta["sha256"].items():
            self.assertEqual(digest(out / name), expected, name)
        actions = DESKTOP.parents[1] / "security/native_actions.json"
        self.assertEqual(digest(actions), digest(out / actions.name))

    def test_rejects_incomplete_and_changed_base_before_copying(self):
        incomplete = dict(self.meta, sha256=self.meta["sha256"].copy())
        del incomplete["sha256"]["owner-session.mjs"]
        self.marker.write_text(json.dumps(incomplete), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            self.stage(self.base, self.target, self.renderer)
        self.assertFalse(self.target.exists())
        self.marker.write_text(json.dumps(self.meta), encoding="utf8")
        (self.app / "owner-session.mjs").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Unexpected desktop module"):
            self.stage(self.base, self.target, self.renderer)
        self.assertFalse(self.target.exists())
