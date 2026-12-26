"""Add the optional Windows account window to a staged desktop package."""

import json
import shutil
from pathlib import Path

from assemble import digest

SRC = Path(__file__).resolve().parent
FILES = (
    "owner-preload.cjs",
    "owner-session.mjs",
    "owner-window.mjs",
    "owner.html",
    "owner-ui.js",
    "owner.css",
    "device.mjs",
)


def patch(path, old, new):
    script = path.read_text("utf8")
    if script.count(old) != 1:
        raise ValueError("Unrecognized desktop anchor " + path.name)
    path.write_text(script.replace(old, new), "utf8", newline="\n")


def enable(dest):
    resources = dest / "resources"
    out = resources / "app"
    dist = out / "dist"
    marker = resources / "platform-release.json"
    meta = json.loads(marker.read_text("utf8"))
    if (
        meta["target"] != "gateway-mvp"
        or meta["profile"] != "SafeTrial"
        or meta["default_external_send"] is not False
    ):
        raise ValueError("Wrong deployment")
    main = dist / "electron-main.mjs"
    if "desktop-account-v1" in meta["capabilities"]:
        raise ValueError("Desktop account already configured")
    for name in FILES:
        shutil.copy2(SRC / name, out / name)
    bootstrap = out / "cloud-bootstrap.mjs"
    patch(
        bootstrap,
        "import { credentials } from './login.mjs'",
        "import { ownerCredentials } from './owner-window.mjs'",
    )
    patch(
        bootstrap,
        "token:credentials(config,{ open:url => shell.openExternal(url), secure:safeStorage, profile }),",
        "token:ownerCredentials(),",
    )
    patch(
        main,
        "import {cloudTransport,setCloudPrimary} from '../cloud-bootstrap.mjs';",
        "import {cloudTransport,setCloudPrimary,trustedPrimary as xtTrustedPrimary} from '../cloud-bootstrap.mjs';\n"
        "import {startOwner as xtStartOwner,ownerPrimaryReady as xtOwnerReady} from '../owner-window.mjs';",
    )
    patch(
        main,
        "app10.whenReady().then(() => {",
        """app10.whenReady().then(async () => {
      try {
        if (!await xtStartOwner(cloudTransport,xtTrustedPrimary)) return;
      } catch {
        const {dialog} = await import('electron');
        dialog.showErrorBox('小团','无法打开账号登录。请通过桌面的「小团」快捷方式启动，并检查原有设备授权。');
        app10.exit(1);return;
      }""",
    )
    patch(
        main,
        "setCloudPrimary(createdMainWindow.webContents);",
        "setCloudPrimary(createdMainWindow.webContents);\n    xtOwnerReady(createdMainWindow.webContents);",
    )
    preload = dist / "electron-preload.js"
    with preload.open("a", encoding="utf8", newline="\n") as f:
        f.write(
            "\n;require('electron').contextBridge.exposeInMainWorld('xiaotuanOwner',Object.freeze({open:()=>require('electron').ipcRenderer.invoke('xt-account:open')}));\n"
        )
    from native_bundle import install
    install(out, meta, patch)
    meta["capabilities"].append("desktop-account-v1")
    meta["sha256"].update(
        {file: digest(out / file) for file in (*FILES, "cloud-bootstrap.mjs", "cloud-entry.mjs")}
    )
    meta["renderer_sha256"] = digest(dist / "renderer-manifest.json")
    meta["desktop_brand"].update(
        script=digest(SRC / "Open-Mvp.ps1"),
        launcher=digest(dest / "Xiaotuan.exe"),
        native_main=digest(main),
        native_preload=digest(preload),
    )
    marker.write_text(json.dumps(meta, indent=2), "utf8")
