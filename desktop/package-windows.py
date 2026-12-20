"""Assemble a dedicated cloud client from the pinned Windows desktop release."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess


def patch_native_bundle(dist, *, joint=False):
    main = dist / "electron-main.mjs"
    source = main.read_text(encoding="utf-8")
    edits = {
        "protocol.registerSchemesAsPrivileged([": """
      {scheme:"pa-cloud",privileges:{standard:true,secure:true,supportFetchAPI:true}},""",
        "const createdMainWindow = mainWindow;": """
  setCloudPrimary(createdMainWindow.webContents);""",
        "async function resolveRemoteBackend(profile, options = {}) {": """
  return cloudTransport.descriptor();""",
        "function createPrimaryRemoteConnection(remote, logs, windowState) {": """
  if (remote.gatewayEndpoint?.personalAgentCloud) return {...remote, logs, ...windowState};""",
        "async function waitForRemoteHermes(remote) {": """
  if (remote.gatewayEndpoint?.personalAgentCloud) {
    await fetchJsonForBackend(remote, "/api/status");
    return;
  }""",
        'async function ensureRegistryBackend(connectionId, profile, managedUpdateCorrelation = "", opts = {}) {': """
  if (!connectionId || connectionId === "local") return ensureBackend(profile, opts);""",
        'async function mintLocalGatewayTicket(endpoint, purpose = "interactive") {': """
  if (endpoint.personalAgentCloud) return cloudTransport.ticket(endpoint, purpose);""",
        "async function routedTicketEndpoint(endpoint, urlOrProfile, launchHome, method) {": r"""
  if (endpoint.personalAgentCloud) {
    const name = /^[a-z]+:\/\//.test(urlOrProfile) ? scopedProfileOf(new URL(urlOrProfile), method) : urlOrProfile;
    return {...endpoint, cloudProfile: !name || name === "current" ? "default" : name};
  }""",
        "async function restartAttachedLocalGateway(profile) {": """
  return; // This client attaches to a remote systemd-owned gateway.""",
    }
    for anchor, addition in edits.items():
        if source.count(anchor) != 1:
            raise ValueError("Native release adapter does not match " + anchor)
        source = source.replace(anchor, anchor + addition)
    main.write_text("import {cloudTransport,setCloudPrimary} from '../cloud-bootstrap.mjs';\n" + source, encoding="utf-8")
    preload = dist / "electron-preload.js"
    with preload.open("a", encoding="utf-8") as out:
        out.write("""
;require('electron').contextBridge.exposeInMainWorld('personalAgentCloud', {
  restrictedRelay: __RESTRICTED_RELAY__,
  request(url, options = {}) { return require('electron').ipcRenderer.invoke('pa-cloud:request', url, options); }
});
""".replace("__RESTRICTED_RELAY__", json.dumps(joint)))


def install_cloud_adapter(app, *, joint=False):
    patch_native_bundle(app / "dist", joint=joint)
    for name in ("cloud-entry.mjs", "cloud-bootstrap.mjs"):
        shutil.copy2(Path(__file__).with_name(name), app / name)
    (app / "cloud-build.mjs").write_text(
        f"export const jointClient = {json.dumps(joint)}\n", encoding="utf-8"
    )


def main():
    parser = argparse.ArgumentParser()
    for name in ("hermes", "renderer", "destination", "identity", "known-hosts"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--ssh-host", required=True)
    parser.add_argument("--joint", action="store_true",
                        help="Build for the isolated stage-3 desk-a relay with a separate Windows profile")
    args = parser.parse_args()
    root = args.hermes.resolve()
    release = root / "apps/desktop/release/win-unpacked"
    stamp = json.loads((release / "resources/install-stamp.json").read_text())
    if stamp["commit"] != "4d04303818b61bf3aa09278af48356315515965b":
        raise SystemExit("Build against the installed renderer revision first")
    out = args.destination.resolve()
    out.mkdir(parents=True, exist_ok=False)
    shutil.copytree(release, out, dirs_exist_ok=True, ignore=shutil.ignore_patterns("app.asar", "app.asar.unpacked"))
    app = out / "resources/app"
    subprocess.run([str(root / "node_modules/.bin/asar.cmd"), "extract",
                    str(release / "resources/app.asar"), str(app)], check=True)
    shutil.copytree(args.renderer, app / "dist", dirs_exist_ok=True)
    install_cloud_adapter(app, joint=args.joint)
    manifest = app / "package.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["main"] = "cloud-entry.mjs"
    manifest.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")
    settings = {"sshHost":args.ssh_host, "identity":str(args.identity.resolve()),
                "knownHosts":str(args.known_hosts.resolve())}
    (app / "cloud-connection.json").write_text(json.dumps(settings,indent=2),encoding="utf-8")


if __name__ == "__main__":
    main()
