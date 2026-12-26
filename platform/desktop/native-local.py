"""Private stdio bridge for the Windows-only model manager. Never opens an HTTP listener."""
from __future__ import annotations
import asyncio
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

READS={"status","hardware","catalog","jobs","search","search/files"}
WRITES={"runtime/install","quickstart","download","download/pause","download/resume","activate","preview",
        "eject","server","download-browsed","sideload"}


def valid(verb, path):
    if not isinstance(path,str) or not path.startswith("/api/local-models/") or len(path)>4096:
        return False
    address=urlsplit(path)
    if address.scheme or address.netloc or address.fragment or "\\" in path or any(ord(c)<33 for c in path):
        return False
    name=address.path.removeprefix("/api/local-models/")
    if address.query and (verb!="GET" or name not in ("search","search/files")):
        return False
    if verb=="GET":
        return name in READS or bool(re.fullmatch(r"jobs/[a-zA-Z0-9_-]{1,128}",name))
    if verb=="DELETE":
        return bool(re.fullmatch(r"models/[a-zA-Z0-9_][a-zA-Z0-9._+%-]{0,199}",name) and "%2f" not in name.lower()
                    and "%5c" not in name.lower())
    return verb=="POST" and name in WRITES


async def preview(runtime,body,client):
    messages=body.get("messages")
    model=body.get("model")
    if (not isinstance(model,str) or not re.fullmatch(r"[\w][\w.+-]{0,199}",model)
        or not isinstance(messages,list) or not 1<=len(messages)<=9 or len(messages)%2!=1
        or len(json.dumps(messages,ensure_ascii=False))>14500):
        raise ValueError()
    for i,msg in enumerate(messages):
        if (not isinstance(msg,dict) or set(msg)!={"role","content"} or
            msg["role"]!=("assistant" if i%2 else "user") or
            not isinstance(msg["content"],str) or not 0<len(msg["content"])<=4096):
            raise ValueError()
    endpoint=runtime._state_endpoint()
    if (not endpoint or not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/v1",endpoint["base_url"]) or
        not endpoint.get("api_key") or model!=runtime._active_llamacpp_model_id() or
        model not in runtime.bootstrap.staged_model_ids()):
        raise ValueError()
    response=await client.post(endpoint["base_url"]+"/chat/completions",
        headers={"Authorization":"Bearer "+endpoint["api_key"]},
        json={"model":model,"messages":messages,"max_tokens":768,"stream":False},timeout=115)
    response.raise_for_status()
    text=response.json()["choices"][0]["message"]["content"]
    if not isinstance(text,str) or not text.strip():
        raise ValueError()
    return {"text":text[:4096]}


async def serve(source,home,output):
    if (not source.is_absolute() or not home.is_absolute() or not sys.flags.isolated
        or not (source/"hermes_cli/web_routers/local_models.py").is_file()):
        raise SystemExit("Missing local runtime")
    sys.path.insert(0,str(source))
    from hermes_constants import get_hermes_home, get_default_hermes_root
    if (get_hermes_home().resolve()!=home.resolve() or home.resolve()==source.parent.resolve()
        or not get_default_hermes_root().resolve().is_relative_to(home.resolve().parent)):
        raise SystemExit("Dedicated local profile required")
    from fastapi import FastAPI
    from httpx import AsyncClient, ASGITransport
    from hermes_cli.web_routers import local_models
    # Prevent a background catalog update on opening settings. Network operations
    # are explicit (browsing, engine install, selected model downloads).
    local_models.catalog.refresh_catalog_soon=lambda:None
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    app.include_router(local_models.router)
    async with (AsyncClient(transport=ASGITransport(app=app),base_url="http://localhost",trust_env=False) as api,
                AsyncClient(trust_env=False,follow_redirects=False) as local):
        def emit(reply):
            output.write((json.dumps(reply,ensure_ascii=False,separators=(",",":"))+"\n").encode())
            output.flush()

        async def infer(seq,body):
            try:
                result=await preview(local_models,body,local)
                emit({"seq":seq,"status":200,"value":result})
            except Exception:
                emit({"seq":seq,"status":502,"value":None})

        pending=None
        while True:
            line=await asyncio.to_thread(sys.stdin.buffer.readline,64001)
            if not line or len(line)>64000 or not line.endswith(b"\n"):
                break
            seq=None
            try:
                msg=json.loads(line)
                seq=msg["seq"]
                verb=msg["verb"]
                path=msg["path"]
                if type(seq) is not int or not valid(verb,path):
                    raise ValueError()
                if verb=="POST" and type(msg.get("body")) is not dict:
                    raise ValueError()
                if verb!="POST" and msg.get("body") is not None:
                    raise ValueError()
                if path=="/api/local-models/preview":
                    if pending and not pending.done():
                        raise ValueError()
                    pending=asyncio.create_task(infer(seq,msg["body"]))
                    continue
                response=await api.request(verb,path,**({"json":msg["body"]} if verb=="POST" else {}))
                if len(response.content)>2_000_000:
                    raise ValueError()
                reply={"seq":seq,"status":response.status_code,"value":response.json() if response.is_success else None}
            except Exception:
                reply={"seq":seq,"status":502,"value":None}
            emit(reply)
        if pending and not pending.done():
            pending.cancel()
            await asyncio.gather(pending,return_exceptions=True)


if __name__=="__main__":
    output=sys.stdout.buffer
    sys.stdout=sys.stderr
    asyncio.run(serve(Path(sys.argv[1]),Path(sys.argv[2]),output))
