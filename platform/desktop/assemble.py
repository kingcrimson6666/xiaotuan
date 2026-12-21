"""Assemble a gateway-only build from the pinned, already adapted desktop.

The base must be the isolated joint edition. Credentials stay outside the app.
"""
from pathlib import Path
import argparse
import hashlib
import json
import shutil
import subprocess


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def brand_runtime(dest, out, dist):
    # All primary, fallback and tray lookup locations in the pinned app.
    for directory, name in ((dest / 'resources', 'icon.ico'), (out / 'assets', 'icon.ico'),
                            (out / 'assets', 'icon-dark.ico'), (out / 'assets', 'icon.png'),
                            (out / 'assets', 'icon-dark.png'), (dist, 'apple-touch-icon.png'),
                            (out / 'public', 'apple-touch-icon.png')):
        directory.mkdir(exist_ok=True)
        shutil.copy2(dist / ('xiaotuan' + Path(name).suffix), directory / name)
    package = out / 'package.json'
    if package.exists():
        info = json.loads(package.read_text('utf8'))
        info['productName'] = '小团'
        package.write_text(json.dumps(info, ensure_ascii=False, indent=2), 'utf8')
    # Native startup overwrites the earlier process identity. Change only
    # audited bindings, leaving storage locations and Hermes API names alone.
    main = dist / 'electron-main.mjs'
    script = main.read_text(encoding='utf8')
    replacements = {
        'setAppUserModelId(IDENTITY_APP_NAME ? PRODUCT_IDENTITY.appId : "com.nousresearch.hermes")':
            'setAppUserModelId("Xiaotuan.PersonalAgent.Windows")',
        'tray.setToolTip("Hermes")': 'tray.setToolTip("小团")',
        'label: "Show Hermes"': 'label: "显示小团"',
        'label: "Quit Hermes"': 'label: "退出小团"',
    }
    for anchor, value in replacements.items():
        if script.count(anchor) != 1:
            raise ValueError('Unrecognized native Windows window or tray binding')
        script = script.replace(anchor, value)
    native_icon = "const icon = getAppIconPath();\n  const savedWindowState = readWindowState();"
    if script.count(native_icon) != 1:
        raise ValueError("Unexpected icon lookup in native desktop")
    script = script.replace(native_icon, native_icon.replace("getAppIconPath()", 'path70.join(process.resourcesPath, "icon.ico")'))
    main.write_text(script, encoding='utf8', newline='\n')


def build_launcher(src, dest, dist):
    import os
    import tempfile
    compiler = Path(os.environ['SystemRoot']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    with tempfile.TemporaryDirectory() as temp:
        source = Path(temp) / 'XiaotuanLauncher.cs'
        text = (src / source.name).read_text('utf8').replace('__SCRIPT_DIGEST__', digest(src / 'Open-Mvp.ps1').upper())
        source.write_text(text, encoding='utf-8-sig')
        subprocess.run([str(compiler), '/nologo', '/target:winexe', '/platform:x64', '/optimize+',
                        '/reference:System.Windows.Forms.dll', '/win32icon:' + str(dist / 'xiaotuan.ico'),
                        '/out:' + str(dest / 'Xiaotuan.exe'), str(source)], check=True, timeout=50)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    parser.add_argument("renderer", type=Path)
    parser.add_argument("ws", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--mvp", action="store_true", help="isolated device certificate edition")
    parser.add_argument("--safe-tools", action="store_true", help="separate trial profile and reviewed actions")
    parser.add_argument("--rcedit", type=Path, help="optional pinned Windows rcedit executable for the staged desktop copy")
    parser.add_argument("--desktop-account", action="store_true", help="enable the account window for a registered Windows device")
    args = parser.parse_args()
    if args.desktop_account and not (args.mvp and args.safe_tools and args.rcedit):
        parser.error("--desktop-account requires --mvp, --safe-tools and --rcedit")
    if args.rcedit and not (args.mvp and args.safe_tools):
        parser.error("--rcedit requires the branded MVP workspace")
    src = Path(__file__).resolve().parent
    desktop = src.parents[1] / "desktop"
    base, dest = args.base.resolve(strict=True), args.dest.resolve()
    app = base / "resources/app"
    marker = json.loads((base / "resources/personal-agent-release.json").read_text())
    if (marker["target"] != "stage3-candidate" or marker["delivery"] != "mock-only"
            or not marker["build"].startswith("edb7fac") or dest.exists() or base in dest.parents):
        raise ValueError("expected unmodified edb7fac and a new output path")
    for name in ("dist/electron-main.mjs", "dist/electron-preload.js"):
        if digest(app / name) != marker[name]:
            raise ValueError("unexpected adapter base")
    ws = json.loads((args.ws / "package.json").read_text())
    if ws["name"] != "ws" or ws["version"] != "8.21.1":
        raise ValueError("use the desktop lockfile version of ws")
    if not (args.renderer / "renderer-manifest.json").is_file():
        raise ValueError("expected Vite desktop bundle")
    if args.safe_tools:
        import sys
        sys.path.insert(0, str(src.parent / 'tools'))
        from mvp_renderer import signature
        identity = args.renderer / 'pa-workspace-renderer.json'
        if not identity.is_file() or json.loads(identity.read_text('utf8')) != signature():
            raise ValueError('rebuild the complete renderer from the current Personal Agent sources')
    if args.mvp and args.safe_tools:
        for asset in ("xiaotuan.ico", "xiaotuan.png"):
            if not (args.renderer / asset).is_file() or digest(args.renderer / asset) != digest(desktop / "brand" / asset):
                raise ValueError("Unexpected desktop branding asset")
        if not (base / 'Hermes.exe').is_file():
            raise ValueError('Expected the pinned Windows executable')
    shutil.copytree(base, dest, ignore=shutil.ignore_patterns("cloud-connection.json", "cloud-bootstrap.mjs",
                     "cloud-entry.mjs", "personal-agent-release.json", "*.pem", "*.key", "*.token", "dist"))
    out = dest / "resources/app"
    dist = out / "dist"
    shutil.copytree(args.renderer, dist)
    for subtree in ("native", "node_modules"):
        shutil.copytree(app / "dist" / subtree, dist / subtree)
    for name in ("electron-main.mjs", "electron-preload.js", ".hermes-product",
                 "hermes-build.json", "preview-guest-preload.js"):
        shutil.copy2(app / "dist" / name, dist / name)
    with (dist / "electron-preload.js").open("a", encoding="utf8") as f:
        f.write("\n;require('electron').ipcRenderer.on('pa-cloud:change', (_,info) => {"
                "document.documentElement.dataset.paEvents = info.online ? 'online' : 'offline';"
                "window.dispatchEvent(new CustomEvent('pa-platform-change',{detail:{reset:!!info.reset}}));});\n")
    for name in ("client.mjs", "login.mjs", "batch.mjs", "device.mjs"):
        shutil.copy2(src / name, out / name)
    shutil.copytree(args.ws, out / "node_modules/ws")
    base_policy = (desktop / "cloud-bootstrap.mjs").read_text("utf8")
    policy = base_policy[base_policy.index("const id ="):base_policy.index("export function sshArgs")]
    primary = base_policy[base_policy.index("let primaryContents"):]
    bootstrap = (src / "bootstrap.mjs").read_text("utf8") + "\n" + policy + "\n" + primary
    if "sshArgs" in bootstrap or "node:child_process" in bootstrap:
        raise RuntimeError("unexpected SSH dependency")
    (out / "cloud-bootstrap.mjs").write_text(bootstrap, "utf8")
    entry = (desktop / "cloud-entry.mjs").read_text("utf8")
    entry = entry[:entry.index("// The env route")] + entry[entry.index("process.env.HERMES_DESKTOP_REMOTE_URL"):]
    entry = entry.replace("JointHome", "GatewayHome").replace("JointProfile", "GatewayProfile")
    entry = entry.replace("ssh-managed-native-grants", "platform-managed-grants").replace("云端联验版", "网关联验版")
    if args.mvp:
        entry = entry.replace("GatewayHome", "MvpHome").replace("GatewayProfile", "MvpProfile")
        entry = entry.replace("网关联验版", "MVP 内测版")
        entry = entry.replace("const indexUrl =", """if (process.argv.includes('--pa-enroll-device')) {
  app.setPath('userData', process.env.HERMES_DESKTOP_USER_DATA_DIR)
  app.whenReady().then(async () => {
    const {safeStorage} = await import('electron')
    const {enroll} = await import('./device.mjs')
    await enroll(app.getPath('userData'), safeStorage)
    app.exit(0)
  }).catch(() => app.exit(1))
} else {
const indexUrl =""") + "\n}\n"
        if "await enroll(" not in entry:
            raise ValueError("incompatible entry point")
        bootstrap = bootstrap.replace("const ca = config.ca ?", """if (!config.deviceLogin || config.testTokenFile || config.oidc) throw Error('需要已登记的内测设备')
  const ca = config.ca ?""")
        if "需要已登记" not in bootstrap:
            raise ValueError("incompatible bootstrap")
        (out / "cloud-bootstrap.mjs").write_text(bootstrap, "utf8")
    if args.safe_tools:
        label = "Mvp" if args.mvp else "Gateway"
        name = "SafeTrial" if args.mvp else "SafeLab"
        entry = entry.replace(label+"Home",name+"Home").replace(label+"Profile",name+"Profile")
        entry = entry.replace("MVP 内测版" if args.mvp else "网关联验版","云端工具内测" if args.mvp else "工具验收")
        if args.mvp:
            brand_runtime(dest, out, dist)
            if args.rcedit:
                build_launcher(src, dest, dist)
                # Change only the staged, unsigned Windows copy. Keep the exe
                # filename stable for the installed launcher's single-instance check.
                subprocess.run([str(args.rcedit.resolve(strict=True)), str(dest / "Hermes.exe"),
                                "--set-icon", str(dist / "xiaotuan.ico"),
                                "--set-version-string", "ProductName", "小团",
                                "--set-version-string", "FileDescription", "小团"],
                               check=True, timeout=60)
            for module in ("web-trial.mjs","web-launch.mjs"):
                shutil.copy2(src / module, out / module)
            public=out/"web"
            public.mkdir()
            for asset in ("index.html","app.js","style.css","transfer.js"):
                shutil.copy2(desktop.parent/"static"/asset, public/asset)
            needle="if (process.argv.includes('--pa-enroll-device')) {"
            if entry.count(needle)!=1:
                raise ValueError("incompatible device entry")
            entry=entry.replace("Personal Agent · 云端工具内测", "小团")
            if "HERMES_DESKTOP_APP_NAME = '小团'" not in entry:
                raise ValueError("incompatible desktop brand entry")
            entry=entry.replace(needle,"""const webTrial=process.argv.includes('--pa-web-trial')
if (!webTrial && process.platform === 'win32') {
  const appId = 'Xiaotuan.PersonalAgent.Windows'
  const icon = path.join(process.resourcesPath, 'icon.ico')
  const launcher = path.join(process.env.LOCALAPPDATA, 'PersonalAgent', 'MvpAccess', 'Xiaotuan.exe')
  app.setAppUserModelId(appId)
  app.on('browser-window-created', (_, win) => {
    const brand = () => {
      if (win.isDestroyed()) return
      win.setIcon(icon)
      win.setAppDetails({appId, appIconPath:icon, appIconIndex:0,
        relaunchCommand:'"' + launcher + '"', relaunchDisplayName:'小团'})
    }
    brand()
    win.once('ready-to-show', brand)
    win.on('show', brand)
  })
}
if(webTrial) {
  const webProfile=process.argv.includes('--pa-mvp-web') ? 'MvpCheckProfile' : 'SafeTrialWebProfile'
  process.env.HERMES_DESKTOP_USER_DATA_DIR = path.join(process.env.LOCALAPPDATA,'PersonalAgent',webProfile)
}
if(webTrial || process.argv.includes('--pa-enroll-device')) {
  const {mkdir} = await import('node:fs/promises')
  await mkdir(process.env.HERMES_DESKTOP_USER_DATA_DIR,{recursive:true})
  app.setPath('userData',process.env.HERMES_DESKTOP_USER_DATA_DIR)
}
if(webTrial && !process.argv.includes('--pa-enroll-device')) {
  const {runWeb} = await import('./web-launch.mjs')
  // Electron emits ready only after this module finishes evaluating.
  void runWeb(process.env.HERMES_DESKTOP_USER_DATA_DIR)
} else """+needle)
        if name+"Profile" not in entry or "tools" not in bootstrap:
            raise ValueError("missing dedicated workspace or tool routes")
    (out / "cloud-entry.mjs").write_text(entry, "utf8")
    assert not (out / "cloud-connection.json").exists()
    manifest = {"base": marker["build"], "target": "gateway-mvp" if args.mvp else "gateway-lab", "delivery": "mock-only",
                "sha256": {p.name: digest(p) for p in out.glob("*.mjs")}}
    if args.safe_tools:
        manifest.update(delivery="reviewed-report-v1",profile=name,
                        capabilities=["task-file-v1","source-v1","reviewed-report-v1","workspace-v1","managed-tools-v1"],
                        default_external_send=False,renderer_sha256=digest(dist/"renderer-manifest.json"))
    if args.mvp and args.safe_tools:
        manifest["web_sha256"]={f.name:digest(f) for f in (out/"web").iterdir()}
        manifest["desktop_brand"] = {"name": "小团", "icon": digest(dist / "xiaotuan.ico"),
                                     "logo": digest(dist / "xiaotuan.png"),
                                     "binary": digest(dest / "Hermes.exe"),
                                     "app_id": "Xiaotuan.PersonalAgent.Windows",
                                     "native_main": digest(dist / "electron-main.mjs")}
        if args.rcedit:
            manifest["desktop_brand"]["launcher"] = digest(dest / "Xiaotuan.exe")
            manifest["desktop_brand"]["script"] = digest(src / "Open-Mvp.ps1")
    (dest / "resources/platform-release.json").write_text(json.dumps(manifest, indent=2), "utf8")
    if args.desktop_account:
        from owner_bundle import enable
        enable(dest)
    print("Gateway-only desktop assembled, no endpoint credentials embedded")


if __name__ == "__main__":
    main()
