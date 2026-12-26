"""Reproducible staged upgrade of a previously installed Xiaotuan owner build."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil

from assemble import digest
from native_bundle import install, SOURCE
from owner_bundle import FILES as OWNER_FILES, patch


def stage(base: Path, target: Path, renderer: Path):
    base, target, renderer = base.resolve(), target.resolve(), renderer.resolve()
    old = base/"resources"/"app"
    marker = base/"resources"/"platform-release.json"
    meta = json.loads(marker.read_bytes())
    if (meta["target"]!="gateway-mvp" or meta["profile"]!="SafeTrial" or meta["default_external_send"] is not False
            or "desktop-account-v1" not in meta["capabilities"] or "owner-native-v1" in meta["capabilities"]
            or target.exists() or target.is_relative_to(base)):
        raise ValueError("Use a new directory and a verified owner release")
    modules = ("batch.mjs", "client.mjs", "login.mjs", *OWNER_FILES)
    if not set(modules).issubset(meta["sha256"]):
        raise ValueError("Incomplete owner build")
    for name,expected in meta["sha256"].items():
        if Path(name).name!=name or digest(old/name)!=expected:
            raise ValueError("Unexpected desktop module")
    brand=meta["desktop_brand"]
    for key,part in [("binary",base/"Hermes.exe"),("native_main",old/"dist/electron-main.mjs"),
                     ("native_preload",old/"dist/electron-preload.js"),("logo",renderer/"xiaotuan.png"),
                     ("icon",renderer/"xiaotuan.ico")]:
        if digest(part)!=brand[key]:
            raise ValueError("Unexpected artifact: "+key)
    manifest=renderer/"renderer-manifest.json"
    if not manifest.is_file() or not (renderer/"pa-workspace-renderer.json").is_file():
        raise ValueError("Missing renderer build")
    def ignore(folder, names):
        result={"dist"} if Path(folder)==old else set()
        return result|{n for n in names if n.endswith((".token",".key",".pem",".bin.secret"))}
    shutil.copytree(base,target,ignore=ignore)
    resources=target/"resources"
    app=resources/"app"
    dist=app/"dist"
    shutil.copytree(renderer,dist)
    for folder in ("native","node_modules","ds-assets","hermes-frames"):
        if not (dist/folder).exists() and (old/"dist"/folder).is_dir():
            shutil.copytree(old/"dist"/folder,dist/folder)
    for part in (old/"dist").iterdir():
        if part.is_file() and not (dist/part.name).exists():
            shutil.copy2(part,dist/part.name)
    # A staged upgrade must use the same account modules as a clean build.
    # Copying only the window would silently keep the prior session logic.
    for name in modules:
        shutil.copy2(SOURCE/name,app/name)
    install(app,meta,patch)
    meta["sha256"].update({name:digest(app/name) for name in meta["sha256"]})
    meta["renderer_sha256"]=digest(dist/"renderer-manifest.json")
    brand.update(native_main=digest(dist/"electron-main.mjs"),native_preload=digest(dist/"electron-preload.js"))
    (resources/"platform-release.json").write_text(json.dumps(meta,indent=2),"utf8")


if __name__ == "__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("base",type=Path)
    cli.add_argument("target",type=Path)
    cli.add_argument("renderer",type=Path)
    args=cli.parse_args()
    stage(args.base,args.target,args.renderer)
