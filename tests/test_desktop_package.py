import importlib.util
import subprocess
import os
import tempfile
from pathlib import Path
import shutil
import unittest


class NativePackageTest(unittest.TestCase):
    def test_packager_sets_both_sides_of_the_restricted_relay(self):
        script = Path(__file__).resolve().parents[1] / "desktop/package-windows.py"
        spec = importlib.util.spec_from_file_location("desktop_pack", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as temp:
            for joint in (False, True):
                app = Path(temp) / ("joint" if joint else "daily")
                dist = app / "dist"
                dist.mkdir(parents=True)
                (dist / "electron-main.mjs").write_text("\n".join([
                    "protocol.registerSchemesAsPrivileged([",
                    "const createdMainWindow = mainWindow;",
                    "async function resolveRemoteBackend(profile, options = {}) {",
                    "function createPrimaryRemoteConnection(remote, logs, windowState) {",
                    "async function waitForRemoteHermes(remote) {",
                    'async function ensureRegistryBackend(connectionId, profile, managedUpdateCorrelation = "", opts = {}) {',
                    'async function mintLocalGatewayTicket(endpoint, purpose = "interactive") {',
                    "async function routedTicketEndpoint(endpoint, urlOrProfile, launchHome, method) {",
                    "async function restartAttachedLocalGateway(profile) {",
                ]), encoding="utf-8")
                module.install_cloud_adapter(app, joint=joint)
                flag = str(joint).lower()
                self.assertIn(f"restrictedRelay: {flag}", (dist / "electron-preload.js").read_text(encoding="utf8"))
                self.assertIn(f"jointClient = {flag}", (app / "cloud-build.mjs").read_text(encoding="utf8"))
                if shutil.which("node"):
                    probe = """import {sshArgs} from './cloud-bootstrap.mjs'
const cfg={sshHost:'test@host',identity:process.cwd()+'/test',knownHosts:process.cwd()+'/known'}
process.stdout.write(sshArgs(cfg,[]).at(-1))"""
                    remote = subprocess.check_output(["node", "--input-type=module", "-e", probe], cwd=app, text=True)
                    self.assertIn("/app/deploy/native_desktop_session.py", remote)
                    self.assertEqual("--device example-desktop" in remote, joint)
                    self.assertEqual("HOME=/var/lib/xiaotuan " in remote, not joint)

    def test_pinned_main_and_preload_adapters_keep_native_protocol(self):
        supplied = os.environ.get("XT_HERMES_DESKTOP_DIST")
        dist = Path(supplied) if supplied else None
        if not dist or not dist.exists():
            self.skipTest("Pinned desktop artifacts unavailable")
        script = Path(__file__).resolve().parents[1] / "desktop/package-windows.py"
        spec = importlib.util.spec_from_file_location("desktop_pack", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)
            for name in ("electron-main.mjs", "electron-preload.js"):
                shutil.copyfile(dist / name, target / name)
            module.patch_native_bundle(target)
            for name in ("electron-main.mjs", "electron-preload.js"):
                subprocess.run(["node", "--check", str(target/name)], check=True)
            source = (target/"electron-main.mjs").read_text(encoding="utf8")
            self.assertIn("localGatewayDials.prepare(", source)
            self.assertIn('if (endpoint.personalAgentCloud) return cloudTransport.ticket(', source)


if __name__ == '__main__':
    unittest.main()
