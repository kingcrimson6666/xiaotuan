"""Serialized requests to the pinned upstream router. No listener or background scheduler."""

import asyncio
from contextlib import redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import sys


async def run(source):
    source = Path(source)
    if not source.is_absolute() or source.resolve() != source:
        raise ValueError()
    import httpx
    from fastapi import FastAPI
    sys.path.insert(0, str(source))
    # No user plugins, lifecycle hooks, agents or scheduled dispatch belong in
    # the board store. Bind the upstream safe-worker configuration only in
    # this fresh private child, before importing any Hermes runtime layer.
    from agent.safe_worker_policy import _bind_safe_worker_policy, safe_worker_enabled
    _bind_safe_worker_policy(safe_mode=True, ignore_user_config=True, config={
        "kanban": {"dispatch_in_gateway": False, "auto_decompose": False, "auto_promote_children": False}
    })
    if not safe_worker_enabled():
        raise RuntimeError("Private board policy not bound")
    import hermes_constants
    if Path(hermes_constants.get_hermes_home()).resolve() != Path.cwd():
        raise ValueError()
    path = source / "plugins" / "kanban" / "dashboard" / "plugin_api.py"
    if path.resolve() != path:
        raise ValueError()
    spec = spec_from_file_location("_xt_bundled_kanban", path)
    plugin = module_from_spec(spec)
    sys.modules[spec.name] = plugin
    spec.loader.exec_module(plugin)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(plugin.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost",
                                 trust_env=False, follow_redirects=False) as client:
        while raw := sys.stdin.buffer.readline(240_001):
            if len(raw) > 240_000 or not raw.endswith(b"\n"):
                return
            method, suffix, params, body = json.loads(raw)
            response = await client.request(method, "/" + suffix, params=params, json=body)
            if len(response.content) > 2_500_000:
                result = [413, {}]
            else:
                result = [response.status_code, response.json() if response.status_code == 200 else {}]
            print(json.dumps(result, ensure_ascii=False), file=sys.__stdout__, flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    with redirect_stdout(sys.stderr):
        asyncio.run(run(sys.argv[1]))
