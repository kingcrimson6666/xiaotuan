"""Owner-only Hermes controls, carried on the existing authenticated native stream.

The server chooses the resource and the target host. A gateway token by itself
does not grant management access. Each command is signed by the enrolled
desktop, bound to a single connection and sequence number. UI approval occurs
in the main process before it signs an exact mutation, never in model output.
"""
from __future__ import annotations

import asyncio
import base64
from collections import Counter
import json
from pathlib import Path
import re
import secrets
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from .gateway_transport import PrivateGateway

ACTIONS = json.loads(Path(__file__).with_name("native_actions.json").read_text("utf8"))
DOMAIN = "xt/native/v1"
MAX_BYTES = 130000
MAX_RESPONSE = 3000000
SEGMENT = re.compile(r"[A-Za-z0-9_@.+:-]{1,190}")
HEADER = re.compile(r"[a-zA-Z0-9_-]{1,80}")
SENSITIVE_KEY = re.compile(
    r"(?:^|_)(?:secret|token|password|authorization|cookie|api_key|private_key|client_secret|access_key|bot_token|auth_token|refresh_token)$", re.I)
SECRET_TEXT = re.compile(r"(?:\b(?:sk-|sk_|ghp_|gho_|xox[baprs]-)[a-zA-Z0-9._-]{12,}|\bBearer\s+\S{6,}|-----BEGIN [\w ]*PRIVATE KEY-----.*)",re.I|re.S)
DISALLOWED_FIELDS = frozenset({"base_dir", "hermes_home", "home", "gateway_url", "user_id", "owner_id",
                               "device_id", "account_id", "connection_id", "workspace_root"})
ACTIONS_BY_PATH = {}
for verb, names in [("GET", ACTIONS["reads"]), *ACTIONS["confirm"].items()]:
    for name in names:
        signature = (verb, len(name.split("/")))
        ACTIONS_BY_PATH.setdefault(signature, []).append((name, name in ACTIONS["confirm"].get(verb, [])))


class ControlDenied(ValueError):
    pass


def check(condition):
    if not condition:
        raise ControlDenied("此云端操作未获授权")


def _unique(pairs):
    body = dict(pairs)
    check(len(body) == len(pairs))
    return body


def _constant(_):
    raise ControlDenied("无效数字")


def load_json(data):
    return json.loads(data, object_pairs_hook=_unique, parse_constant=_constant)


def encode(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def public_result(value, depth=0):
    check(depth < 52)
    if isinstance(value, list):
        return [public_result(v, depth+1) for v in value]
    if isinstance(value, dict):
        return {k: (("••••••••" if v else v) if SENSITIVE_KEY.search(k) and isinstance(v, str)
                    else public_result(v, depth+1)) for k, v in value.items()
                if k not in ("__proto__", "constructor", "prototype")}
    if isinstance(value, str):
        return SECRET_TEXT.sub("••••••••", value)
    return value


def _scope(obj):
    if isinstance(obj, dict):
        check(not DISALLOWED_FIELDS.intersection(obj))
        for name in ("profile", "profile_id", "profile_name", "target_profile"):
            if name in obj:
                check(obj[name] in ("default", "current", None))
        for sub in obj.values():
            _scope(sub)
    if isinstance(obj, list):
        for sub in obj:
            _scope(sub)


def validate_session_control(params):
    # The canonical RPC is a multiplexer. Never admit a new backend action
    # just because the outer method is known or a device signed the request.
    check(set(params) <= {"session_id", "action", "args", "profile"})
    sid, action, args = params.get("session_id"), params.get("action"), params.get("args")
    check(isinstance(sid, str) and SEGMENT.fullmatch(sid))
    check(isinstance(action, str) and action in ACTIONS["session_controls"] and type(args) is dict)
    if action == "subgoal.add":
        text = args.get("text")
        check(set(args) == {"text"} and isinstance(text, str) and text.strip() and len(text) <= 500)
        check(not SECRET_TEXT.search(text) and not re.search(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", text))
    elif action == "subgoal.remove":
        check(set(args) == {"index"} and type(args["index"]) is int and 1 <= args["index"] < 2**31)
    else:
        check(not args)


def http_target(op):
    check(type(op) is dict and set(op) == {"verb", "path", "body"})
    verb, raw, body = op["verb"], op["path"], op["body"]
    check(type(verb) is str and verb in {"GET", "POST", "PUT", "PATCH", "DELETE"})
    check(type(raw) is str and raw.startswith("/api/") and len(raw) < 16384 and
          all(32 < ord(c) < 127 for c in raw) and "#" not in raw and "\\" not in raw)
    parts = urlsplit(raw)
    check(not parts.netloc and not parts.scheme and parts.path.startswith("/api/"))
    path = parts.path[5:]
    segments = path.split("/")
    check(all(SEGMENT.fullmatch(s) and s not in (".", "..") for s in segments))
    matches = [(name, needs) for name, needs in ACTIONS_BY_PATH.get((verb, len(segments)), ())
               if all(p == ":id" or p == v for p, v in zip(name.split("/"), segments))]
    check(bool(matches))
    # Python 3.10 treats parse_qsl("", strict_parsing=True) as a malformed
    # field. There are no fields to validate when the query is absent.
    query = (parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True,
                       errors="strict", max_num_fields=40) if parts.query else [])
    check(all(HEADER.fullmatch(k) and "\0" not in v and "\r" not in v and "\n" not in v for k, v in query))
    check(all(n == 1 for n in Counter(k for k, _ in query).values()))
    query = dict(query)
    if query.get("profile")=="all" and verb=="GET" and path in ("cron/jobs","sessions","sessions/stats"):
        query["profile"]="default"
    check(query.get("profile") in (None, "default", "current"))
    check(all(k not in query for k in ("token","ticket","api_key","auth","password","cookie","override","return_url")))
    _scope(query)
    check(body is None or (verb != "GET" and type(body) is dict))
    if body is not None:
        check(len(encode(body)) <= MAX_BYTES)
        _scope(body)
        if body.get("profile") == "current":
            body = dict(body, profile="default")
    query["profile"] = "default"
    return path, query, body, any(needs for _, needs in matches)


PROJECT_FIELDS={
    "projects.list":set(),"projects.get":{"id"},"projects.for_cwd":{"cwd"},
    "projects.create":{"name","slug","primary_path","description","icon","color","board_slug","folders","use"},
    "projects.update":{"id","name","description","icon","color","board_slug"},
    "projects.delete":{"id"},"projects.archive":{"id","restore"},"projects.set_active":{"id"},
    "projects.add_folder":{"id","path","label","is_primary"},
    "projects.set_primary":{"id","path"},"projects.remove_folder":{"id","path"},
    "session.cwd.set":{"cwd","session_id"},"session.workspace.move":{"cwd","session_key"},
    "session.create":{"request_id","profile","title","cwd","cwd_explicit","source"}
}


def project_directories(req):
    """The runtime is only given empty directory markers. No file paths are brokered here."""
    action=req["method"]
    params=req["params"]
    if action=="session.mutate" and params.get("operation")=="workspace":
        check(type(params.get("payload")) is dict and set(params["payload"])=={"cwd"})
        paths=[params["payload"]["cwd"]]
    elif action in PROJECT_FIELDS:
        check(set(params)<=PROJECT_FIELDS[action]|{"profile"})
        for name,value in params.items():
            if name in ("use","restore","is_primary","cwd_explicit"):
                check(type(value) is bool)
            elif name!="folders":
                check(value is None or (type(value) is str and len(value)<=1200 and "\x00" not in value))
        paths=params.get("folders",[])
        check(type(paths) is list and len(paths)<=16)
        paths=[*paths]
        if "cwd" in PROJECT_FIELDS[action]:
            paths.append(params.get("cwd"))
        if "path" in PROJECT_FIELDS[action]:
            paths.append(params.get("path"))
        if params.get("primary_path") is not None:
            paths.append(params["primary_path"])
    else:
        return []
    for path in paths:
        check(type(path) is str and len(path)<=600 and path.isprintable())
        check((path=="/workspace" or path.startswith("/workspace/")) and "\\" not in path and ":" not in path)
        bits=path.split("/")[2:]
        check(len(bits)<=24 and all(p not in (".","..","",".git") and len(p.encode())<=245 for p in bits))
    return [] if action=="projects.remove_folder" else list(dict.fromkeys(paths))


class OwnerProof:
    """Verify against a deployment-pinned public certificate, never one supplied by a frame."""
    def __init__(self, device, certificate, *, clock=time.time):
        cert = x509.load_pem_x509_certificate(certificate)
        key = cert.public_key()
        check(isinstance(key,ec.EllipticCurvePublicKey) and isinstance(key.curve,ec.SECP256R1))
        self.device, self.key, self.clock = device, key, clock
        self.start = cert.not_valid_before_utc.timestamp()
        self.end = cert.not_valid_after_utc.timestamp()
        self.fingerprint = cert.fingerprint(hashes.SHA256()).hex()
        self.nonce = secrets.token_urlsafe(32)
        self.last = 0

    def verify(self, data, device):
        check(type(data) is dict and set(data)=={"signed","signature"} and self.device == device)
        signed, signature = data["signed"], data["signature"]
        check(isinstance(signed,str) and len(signed.encode()) <= 210000 and isinstance(signature,str) and len(signature) <= 128)
        try:
            self.key.verify(base64.b64decode(signature,validate=True), signed.encode(), ec.ECDSA(hashes.SHA256()))
        except (InvalidSignature, ValueError) as exc:
            raise ControlDenied("设备签名未通过验证") from exc
        payload=load_json(signed)
        check(isinstance(payload,list) and len(payload)==7)
        domain, nonce, seq, stamp, approved, kind, request=payload
        now=self.clock()
        if not (self.start <= now < self.end and type(stamp) is int and abs(now-stamp)<=60):
            raise ControlDenied("证书或请求时间无效")
        if not (domain==DOMAIN and nonce==self.nonce and type(seq) is int and self.last<seq<2**53):
            raise ControlDenied("请求序号无效或已过期")
        self.last=seq
        check(type(approved) is bool and kind in ("http","rpc") and type(request) is dict)
        if kind=="http":
            _,_,_,confirmation=http_target(request)
        else:
            check(set(request)=={"id","method","params"} and type(request["id"]) in (int,str))
            action=request["method"]
            check(isinstance(action,str) and (action in ACTIONS["rpc_read"]+ACTIONS["rpc_confirm"] or action=="session.create"))
            check(type(request["params"]) is dict)
            _scope(request["params"])
            project_directories(request)
            check(not {"toolsets","tools","base_url","api_key","model","provider",
                       "config","env","system_prompt","system","backend","unsafe","force"}.intersection(request["params"]))
            params=request["params"]
            check("cwd" not in params or action in PROJECT_FIELDS)
            check("source" not in params or (action=="session.create" and params["source"]=="gui"))
            if action=="config.get":
                check(set(params)<={"profile","key","session_id"})
                check(params.get("key") in ("skin","indicator","personality","reasoning","fast","daybreak",
                      "busy","approval_mode","approvals.mode","details_mode","thinking_mode","density",
                      "theme","statusbar","focus","mouse","mtime"))
            if action=="profiles.list":
                check(set(params)<={"profile","include_sessions"})
            if action=="gateway.ping":
                check(set(params)<={"profile","ts","time","timestamp","nonce"})
            if action=="session.control":
                validate_session_control(params)
            if action=="plugins.manage":
                check(params.get("action")=="list" and set(params)<={"action","profile"})
            if action=="session.mutate":
                check(params.get("operation") in ("rename","archive","branch","compress","rewind","undo","workspace"))
                check(set(params)<={"session_id","request_id","expected_revision","expected_generation","operation","payload","profile"})
                p=params.get("payload")
                check(type(p) is dict and (params["operation"]=="workspace" or set(p)<={"archived","title","focus","target_message_id","message_id",
                      "cutoff_message_id","branch_at","at_message_id","source","through_message_id","include_message"}))
            confirmation=action in ACTIONS["rpc_confirm"]
        check(approved is confirmation)
        return kind, request


class OwnerAccess:
    def __init__(self, config, *, local=None):
        self.gateway=PrivateGateway(config)
        self.devices={}
        for entry in config["owners"]:
            raw=Path(entry["certificate"]).read_bytes()
            probe=OwnerProof(entry["device"],raw)
            check(secrets.compare_digest(probe.fingerprint,entry["sha256"]))
            self.devices[(entry["account"],entry["device"])]=raw
        # The same 2 GiB computer also hosts inference, MySQL and Hermes.
        # Bound concurrent profile allocations across all owner connections.
        self.slots=asyncio.Semaphore(3)
        self.local=local

    def proof(self, lease):
        cert=self.devices.get((lease.account,lease.device))
        check(cert is not None)
        return OwnerProof(lease.device,cert)

    async def read_upstream(self, session, upstream, verb, path, query, body, lease):
        args = dict(purpose="native-http")
        token=await asyncio.to_thread(self.gateway.request,"mint",**args)
        check(isinstance(token,str) and await asyncio.to_thread(lease.allowed))
        headers = {"X-Hermes-Gateway-Ticket": token, "Accept":"application/json"}
        raw = None if body is None else encode(body)
        if raw is not None:
            headers["Content-Type"]="application/json"
        target = upstream + "/api/" + path + "?" + urlencode(query)
        from aiohttp import ClientTimeout
        async with session.request(verb,target,headers=headers,data=raw,allow_redirects=False,
                                   timeout=ClientTimeout(total=27)) as response:
            if response.status==204:
                return 200, {"ok":True}
            if response.content_type != "application/json" or 300<=response.status<400:
                return 502, {"detail":"云端接口未返回可用数据"}
            buf=bytearray()
            async for part in response.content.iter_chunked(65536):
                buf.extend(part)
                check(len(buf)<=MAX_RESPONSE)
            if response.status>=400:
                return response.status, {"detail":{
                    401:"云端授权已失效",403:"此工作区未授权此操作",404:"未找到对应的云端资源",
                    409:"云端状态已变化，请刷新后核对",422:"请检查输入和工作区设置",
                    429:"操作过于频繁，稍后再试"}.get(response.status,"云端未能完成这项操作")}
            return response.status,load_json(buf)

    async def http(self, session, upstream, lease, request, *, proof=None):
        path, query, body, confirm=http_target(request)
        verb=request["verb"]
        async with self.slots:
            check(await asyncio.to_thread(lease.allowed))
            async def original(method=verb, resource=path, params=query, payload=body):
                return await self.read_upstream(session,upstream,method,resource,params,payload,lease)
            if self.local:
                result=await self.local(verb,path,query,body,lease,original,proof=proof)
            else:
                result=None
            if result is None:
                check(not confirm and not path.startswith(("fs/","files/","git/","logs","terminal/")))
                result=await original()
            status,value=result
            check(await asyncio.to_thread(lease.allowed))
            visible=public_result(value)
            if status==200 and path=="fs/read-text" and isinstance(visible,dict) and visible.get("text")!=value.get("text"):
                # A partially hidden document must not become a new authoritative copy.
                visible.update(redacted=True,truncated=True)
            return {"status":status,"body":visible}


class OwnerChannel:
    def __init__(self, access, lease, session, upstream, send):
        self.access,self.lease,self.session,self.upstream,self.send=access,lease,session,upstream,send
        self.proof=None
        self.pending=set()

    async def close(self):
        for work in tuple(self.pending):
            work.cancel()
        await asyncio.gather(*self.pending,return_exceptions=True)

    async def _run(self, uid, request, proof):
        try:
            output=await self.access.http(self.session,self.upstream,self.lease,request,proof=proof)
            answer={"jsonrpc":"2.0","id":uid,"result":output}
            check(len(encode(answer)) <= 3900000)
        except Exception as exc:
            print("native_owner_upstream",type(exc).__name__,flush=True)
            answer={"jsonrpc":"2.0","id":uid,"error":{"code":-32008,"message":"云端接口暂时没有响应，请稍后重试"}}
        await self.send(encode(answer).decode())

    @staticmethod
    def failure(uid,exc=None):
        detail=str(exc) if isinstance(exc,ControlDenied) else ""
        if detail not in ("证书或请求时间无效","请求序号无效或已过期","设备签名未通过验证"):
            detail="此设备未获该操作的管理权限，请检查云端授权。"
        return {"jsonrpc":"2.0","id":uid,"error":{"code":-32003,"message":detail}}

    async def process(self,frame):
        uid=frame.get("id")
        check(type(uid) is str and re.fullmatch(r"xt-[a-f0-9-]{36}",uid))
        check(frame.get("jsonrpc")=="2.0" and await asyncio.to_thread(self.lease.allowed))
        if frame.get("method")=="xt.owner.hello":
            check(self.proof is None)
            self.proof=self.access.proof(self.lease)
            await self.send(encode({"jsonrpc":"2.0","id":uid,
                                    "result":{"challenge":self.proof.nonce,"time":int(time.time())}}).decode())
            return None
        check(frame.get("method")=="xt.owner.invoke" and self.proof)
        kind, request=self.proof.verify(frame.get("params"),self.lease.device)
        if kind=="rpc":
            if project_directories(request):
                check(self.access.local is not None)
                await self.access.local.project(self.lease,frame["params"])
                check(await asyncio.to_thread(self.lease.allowed))
            if request["method"]=="session.create":
                from .native_relay import desktop_create
                request=dict(request,params=desktop_create(request["params"],safe_tools=True,workspace=True))
            # Only the outer opaque ID is returned over the authenticated socket.
            # Desktop restores its own RPC ID after matching a live pending request.
            return dict(request,jsonrpc="2.0",id=uid)
        check(len(self.pending)<20)
        task=asyncio.create_task(self._run(uid,request,frame["params"]))
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)
        return None
