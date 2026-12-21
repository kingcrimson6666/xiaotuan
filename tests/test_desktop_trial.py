"""Exercise both private desktop entry points without installing Electron on CI."""
import hashlib
import json
from pathlib import Path
import subprocess
import runpy
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class TrialReleaseTest(unittest.TestCase):
    def test_trial_assembly_separates_web_and_never_waits_for_it_before_ready(self):
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            base = tmp / "base"
            app = base / "resources" / "app"
            dist = app / "dist"
            for d in (dist / "native", dist / "node_modules", tmp / "renderer", tmp / "ws"):
                d.mkdir(parents=True)
            for name in ("electron-main.mjs", "electron-preload.js", ".hermes-product",
                         "hermes-build.json", "preview-guest-preload.js"):
                (dist / name).write_bytes(b"")
            template = b'''app.setAppUserModelId(IDENTITY_APP_NAME ? PRODUCT_IDENTITY.appId : "com.nousresearch.hermes")
const icon = getAppIconPath();
  const savedWindowState = readWindowState();
tray.setToolTip("Hermes")
{label: "Show Hermes"}
{label: "Quit Hermes"}'''
            (dist / "electron-main.mjs").write_bytes(template)
            digest = hashlib.sha256(b"").hexdigest()
            (app.parent / "personal-agent-release.json").write_text(json.dumps({
                "target":"stage3-candidate","delivery":"mock-only","build":"edb7fac-ci",
                "dist/electron-main.mjs":hashlib.sha256(template).hexdigest(), "dist/electron-preload.js":digest
            }))
            (tmp / "ws/package.json").write_text('{"name":"ws","version":"8.21.1"}')
            (tmp / "renderer/renderer-manifest.json").write_text("{}")
            (base / "Hermes.exe").write_bytes(b"synthetic-win-executable")
            for name in ("cloud-connection.json","example.token","example.key","example.pem"):
                (app / name).write_text("synthetic")
            dest = tmp / "Windows"
            command = [sys.executable, "-B", ROOT / "platform/desktop/assemble.py", base,
                       tmp / "renderer", tmp / "ws", dest, "--mvp", "--safe-tools"]
            signature = runpy.run_path(str(ROOT / "platform/tools/mvp_renderer.py"))["signature"]()
            receipt = tmp / "renderer/pa-workspace-renderer.json"
            for condition in ("missing", "stale"):
                with self.subTest(condition=condition):
                    if condition == "stale":
                        expired = {**signature, "desktop/renderer-entry.patch":"0"*64}
                        receipt.write_text(json.dumps(expired))
                    refused = subprocess.run(command, capture_output=True)
                    self.assertNotEqual(refused.returncode, 0)
                    self.assertIn(b"rebuild the complete renderer", refused.stderr)
                    self.assertFalse(dest.exists())
            receipt.write_text(json.dumps(signature))
            for asset in ("xiaotuan.ico", "xiaotuan.png"):
                target = tmp / "renderer" / asset
                target.write_bytes(b"wrong-asset")
                rejected = subprocess.run(command, capture_output=True)
                self.assertNotEqual(rejected.returncode, 0)
                self.assertIn(b"Unexpected desktop branding asset", rejected.stderr)
                self.assertFalse(dest.exists())
                target.write_bytes((ROOT / "desktop/brand" / asset).read_bytes())
            subprocess.run(command, check=True, stdout=subprocess.PIPE)
            result = dest / "resources/app"
            entry = (result / "cloud-entry.mjs").read_text(encoding="utf8")
            self.assertIn("HERMES_DESKTOP_APP_NAME = '小团'", entry)
            self.assertIn("win.setIcon(", entry)
            self.assertIn("win.setAppDetails(", entry)
            self.assertIn("Xiaotuan.exe", entry)
            identity = (result / "dist/electron-main.mjs").read_text("utf8")
            self.assertIn("Xiaotuan.PersonalAgent.Windows", identity)
            self.assertIn("Xiaotuan.PersonalAgent.Windows", entry)
            self.assertIn("appIconPath:icon", entry)
            self.assertIn('process.resourcesPath, "icon.ico"', identity)
            self.assertIn("显示小团", identity)
            self.assertIn("退出小团", identity)
            self.assertNotIn("com.nousresearch.hermes", identity)
            self.assertEqual((dist / "electron-main.mjs").read_bytes(), template)
            for path in ("icon.ico", "app/assets/icon.ico", "app/assets/icon-dark.ico",
                         "app/assets/icon.png", "app/assets/icon-dark.png", "app/dist/apple-touch-icon.png"):
                self.assertEqual((result.parent / path).read_bytes(),
                                 (result / "dist" / ("xiaotuan" + Path(path).suffix)).read_bytes())
            self.assertIn("SafeTrialProfile", entry)
            self.assertIn("SafeTrialWebProfile", entry)
            self.assertNotIn("await runWeb(", entry)
            self.assertLess(entry.index("app.setPath('userData'"), entry.index("void runWeb("))
            self.assertIn("await app.whenReady()", (result / "web-launch.mjs").read_text(encoding="utf8"))
            bootstrap = (result / "cloud-bootstrap.mjs").read_text(encoding="utf8")
            self.assertNotIn("sshArgs", bootstrap)
            self.assertIn("if (!config.deviceLogin || config.testTokenFile || config.oidc)", bootstrap)
            self.assertFalse(any(p.name.startswith("example.") or p.name == "cloud-connection.json"
                                 for p in result.rglob("*")))
            marker = json.loads((result.parent / "platform-release.json").read_bytes())
            self.assertIs(marker["default_external_send"],False)
            self.assertEqual(marker["desktop_brand"]["name"], "小团")
            for key, file in (("binary", dest / "Hermes.exe"), ("icon", result / "dist/xiaotuan.ico"),
                              ("logo", result / "dist/xiaotuan.png")):
                self.assertEqual(marker["desktop_brand"][key], hashlib.sha256(file.read_bytes()).hexdigest())
            self.assertEqual({"index.html","app.js","style.css","transfer.js"}, set(marker["web_sha256"]))
            for group,path in (("sha256",result),("web_sha256",result / "web")):
                for name,expected in marker[group].items():
                    self.assertEqual(hashlib.sha256((path / name).read_bytes()).hexdigest(),expected)
