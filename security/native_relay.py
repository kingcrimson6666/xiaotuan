"""Track single-use native tickets and device-bound connection lifetimes."""

import argparse
import asyncio
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import socket
import struct
from threading import Lock
import time
from urllib.parse import urlsplit

from .native_display import ResumeProjection, visible_page


PROTOCOL = "hermes-gateway-v1"
TICKET_PROTOCOL = "hermes-gateway-ticket."
READ_PATHS = frozenset({"/api/profiles", "/api/profiles/active", "/api/profiles/sessions", "/api/status"})
READINESS = {
    "setup.status": ("provider_configured", "ready", "free_tier_account", "free_tier_route", "other_providers"),
    "setup.runtime_check": ("ok", "free_tier_route"),
}
PARAMETERS = {
    **dict.fromkeys(READINESS, ()),
    "runtime.describe": set(),
    "session.list": {"limit", "scope", "cursor"},
    "session.create": {"request_id", "title"},
    "session.resume": {"session_id", "defer_history", "omit_messages"},
    "session.events.since": {"session_id", "replay_epoch", "last_sequence", "last_seen"},
    "session.status": {"session_id"},
    "session.transcript": {"session_id", "limit", "cursor", "order"},
    "session.control.read": {"session_id"},
    "prompt.submit": {"session_id", "submission_id", "text", "queued", "interrupted",
                      "voice_turn", "voice_context", "surface", "title_preview"},
}


class NativeRequestError(ValueError):
    """A user-visible refusal before admission. Never include request content."""


def desktop_create(params, *, safe_tools, workspace=False):
    # The canonical contract names the surface "gui". "desktop" is a
    # client identity label, not a permitted session.create source.
    result = {k: params[k] for k in ("request_id", "title") if k in params}
    if workspace:
        # Only OwnerChannel calls this after the signed directory check.
        result.update(cwd=params["cwd"], cwd_explicit=True)
        if "profile" in params:
            result["profile"] = params["profile"]
    result.update(source="gui", toolsets=["pa_safe"] if safe_tools else [])
    return result


def _page_params(method, params, clean):
    # Private history projection uses its own cursors. A client can only
    # return the wire protocol's opaque string, never an internal object.
    cursor = params.get("cursor")
    if cursor is None or not isinstance(cursor, str):
        clean.pop("cursor", None)
    elif not 1 <= len(cursor) <= 8192 or not cursor.isprintable():
        raise NativeRequestError("历史分页标记无效，请重新打开会话。")
    if "limit" in clean and (type(clean["limit"]) is not int or not 1 <= clean["limit"] <= 500):
        raise NativeRequestError("每次请读取 1 到 500 条记录。")
    if method == "session.list":
        if clean.get("scope", "live") not in ("live", "stored") or params.get("offset", 0) not in (None, 0):
            raise NativeRequestError("会话列表需要使用新版本的分页方式，请刷新。")
    elif clean.get("order", "oldest") not in ("oldest", "latest") or any(
            params.get(k) is not None for k in ("before", "after")):
        raise NativeRequestError("会话历史需要使用新版本的分页方式，请刷新。")


def _prompt_params(params, clean):
    for key in ("queued", "interrupted", "voice_turn"):
        if key in clean and type(clean[key]) is not bool:
            raise NativeRequestError("排队或语音选项无效，消息未发送。")
    for key, size in (("surface", 48), ("title_preview", 4096), ("voice_context", 16384)):
        if clean.get(key) is None:
            clean.pop(key, None)
        elif not isinstance(clean[key], str) or len(clean[key]) > size or "\x00" in clean[key]:
            raise NativeRequestError("消息附加信息无效或过长，消息未发送。")
    if params.get("display_kind") is not None:
        raise NativeRequestError("云端会话暂不支持隐藏输入，消息未发送。")
    if params.get("attachments") not in (None, []):
        # A client-local path has no meaning on the cloud computer. It must
        # never be treated as a host path or silently sent as a text turn.
        raise NativeRequestError("此图片尚未安全上传到云端，消息未发送。请保留草稿或移除附件。")


def permitted_frame(frame, *, safe_tools=False):
    if (not isinstance(frame, dict) or frame.get("jsonrpc") != "2.0"
            or type(frame.get("id")) not in (int, str)):
        return None
    method, params = frame.get("method"), frame.get("params", {})
    if not isinstance(method, str) or method not in PARAMETERS or not isinstance(params, dict):
        return None
    if params.get("profile") not in (None, "default"):
        return None
    clean = {key: value for key, value in params.items() if key in PARAMETERS[method]}
    if method == "session.create":
        clean = desktop_create(clean, safe_tools=safe_tools)
    elif method in ("session.list", "session.transcript"):
        _page_params(method, params, clean)
    elif method == "prompt.submit":
        _prompt_params(params, clean)
    return dict(jsonrpc="2.0", id=frame["id"], method=method, params=clean)


def readiness_response(frame, request_id, method):
    result = frame.get("result")
    response = {"jsonrpc": "2.0", "id": request_id}
    if not isinstance(result, dict):
        return dict(response, error={"code": -32000, "message": "云端模型状态暂不可用"})
    return dict(response, result={key: result[key] for key in READINESS[method] if type(result.get(key)) is bool})


@dataclass(frozen=True)
class NativeLease:
    account: str
    device: str
    active: object

    def allowed(self):
        try:
            return self.active(self.account, self.device) is True
        except OSError:
            return False

    async def wait_until_revoked(self, interval=0.25):
        while await asyncio.to_thread(self.allowed):
            await asyncio.sleep(interval)


class NativeGrants:
    def __init__(self, active, clock=time.monotonic):
        self.active = active
        self.clock = clock
        self.grants = {}
        self.lock = Lock()

    def issue(self, account, device):
        token = secrets.token_urlsafe(32)
        self.register(token, account, device)
        return token

    def register(self, token, account, device):
        if not isinstance(token, str) or not 32 <= len(token) <= 2048:
            raise ValueError("原生凭据无效")
        lease = NativeLease(account, device, self.active)
        if not lease.allowed():
            raise PermissionError("设备已失效")
        key = sha256(token.encode()).digest()
        with self.lock:
            now = self.clock()
            self.grants = {k: v for k, v in self.grants.items() if v[0] > now}
            if key in self.grants or len(self.grants) >= 512:
                raise PermissionError("原生许可暂不可用")
            self.grants[key] = (now + 30, lease)

    def take(self, token):
        if not isinstance(token, str) or not 32 <= len(token) <= 2048:
            return None
        with self.lock:
            grant = self.grants.pop(sha256(token.encode()).digest(), None)
        if grant and grant[0] > self.clock() and grant[1].allowed():
            return grant[1]
        return None


def register_native_ticket(socket_path, token, account, device):
    """Send a ticket to the fixed, local native admission service."""
    payload = json.dumps({"token": token, "account": account, "device": device}).encode() + b"\n"
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(4)
        connection.connect(socket_path)
        connection.sendall(payload)
        with connection.makefile("rb") as response:
            if response.readline(12) != b"accepted\n":
                raise PermissionError("原生中继未接受本次设备授权")


async def register_local(reader, writer, grants, account, helper_uid):
    try:
        connection = writer.get_extra_info("socket")
        _, uid, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != helper_uid:
            return
        line = await asyncio.wait_for(reader.readline(), timeout=3)
        entry = json.loads(line)
        if not isinstance(entry, dict) or entry.get("account") != account:
            return
        await asyncio.to_thread(grants.register, entry["token"], account, entry["device"])
        writer.write(b"accepted\n")
        await writer.drain()
    except (OSError, ValueError, TypeError, KeyError):
        return
    finally:
        writer.close()
        await writer.wait_closed()


def native_application(upstream, grants, *, upstream_socket=None, safe_tools=False, owner_access=None):
    """Forward a small native chat surface to one privately bound gateway."""
    from aiohttp import ClientError, ClientSession, ClientTimeout, TraceConfig, UnixConnector, WSMsgType, web

    parts = urlsplit(upstream)
    if (parts.scheme != "http" or parts.hostname != "127.0.0.1" or not parts.port
            or upstream != f"http://127.0.0.1:{parts.port}"):
        raise ValueError("原生中继目标必须为固定回环端口")

    async def block_redirect(*_):
        raise ClientError("原生网关不能重定向中继")

    traces = TraceConfig()
    traces.on_request_redirect.append(block_redirect)

    def connector():
        return UnixConnector(path=str(upstream_socket)) if upstream_socket is not None else None

    async def read(request):
        if request.path not in READ_PATHS:
            raise web.HTTPForbidden()
        ticket = request.headers.get("X-Hermes-Gateway-Ticket")
        lease = await asyncio.to_thread(grants.take, ticket)
        if lease is None or request.query.get("profile", "default") != "default":
            raise web.HTTPForbidden()
        async with ClientSession(timeout=ClientTimeout(total=15), trust_env=False, connector=connector()) as client:
            query = {key: request.query[key] for key in ("profile", "limit", "offset") if key in request.query}
            async with client.get(upstream + request.path, params=query, allow_redirects=False,
                                  headers={"X-Hermes-Gateway-Ticket": ticket}) as response:
                if response.content_type != "application/json" or response.status >= 300:
                    raise web.HTTPForbidden()
                data = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    data.extend(chunk)
                    if len(data) > 1048576:
                        raise web.HTTPForbidden()
                if not await asyncio.to_thread(lease.allowed):
                    raise web.HTTPForbidden()
                return web.Response(body=bytes(data), status=response.status, content_type="application/json")

    async def websocket(request):
        parts = [part.strip() for part in request.headers.get("Sec-WebSocket-Protocol", "").split(",")]
        tickets = [part[len(TICKET_PROTOCOL):] for part in parts if part.startswith(TICKET_PROTOCOL)]
        lease = await asyncio.to_thread(grants.take, tickets[0]) if len(tickets) == 1 and PROTOCOL in parts else None
        if lease is None:
            raise web.HTTPForbidden()
        client_ws = web.WebSocketResponse(protocols=(PROTOCOL,), heartbeat=20, max_msg_size=262144)
        async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=6), trust_env=False, connector=connector(),
                                 trace_configs=[traces]) as client:
            async with client.ws_connect(upstream + "/api/ws", protocols=(PROTOCOL, TICKET_PROTOCOL + tickets[0]),
                                         heartbeat=20, max_msg_size=1048576) as owner_ws:
                if owner_ws.protocol != PROTOCOL or not await asyncio.to_thread(lease.allowed):
                    raise web.HTTPForbidden()
                await client_ws.prepare(request)
                pending = {}
                owner = None
                if owner_access is not None:
                    from .native_control import OwnerChannel
                    owner = OwnerChannel(owner_access, lease, client, upstream, client_ws.send_str)
                relay_id_prefix = secrets.token_hex(16) + "-"
                relay_sequence = 0

                def track(frame, original_id, method, session_id=None, projection=None):
                    nonlocal relay_sequence
                    relay_sequence += 1
                    internal_id = f"{relay_id_prefix}{relay_sequence}"
                    pending[internal_id] = (original_id, method, session_id, projection)
                    frame["id"] = internal_id

                async def to_owner():
                    async for message in client_ws:
                        if message.type != WSMsgType.TEXT or not await asyncio.to_thread(lease.allowed):
                            break
                        try:
                            frame = json.loads(message.data)
                        except ValueError:
                            break
                        if owner is not None and isinstance(frame, dict) and frame.get("method") in (
                                "xt.owner.hello", "xt.owner.invoke"):
                            try:
                                extra = await owner.process(frame)
                                if extra is not None and not str(extra["id"]).startswith(relay_id_prefix):
                                    if len(pending)>=96:
                                        raise ValueError()
                                    track(extra,extra["id"],"owner-rpc",None)
                                    await owner_ws.send_json(extra)
                            except (ValueError, TypeError, KeyError, OSError, RecursionError) as exc:
                                uid = frame.get("id")
                                if isinstance(uid, str) and len(uid) <= 80:
                                    print("native_owner_access",type(exc).__name__,flush=True)
                                    await client_ws.send_json(owner.failure(uid,exc))
                            continue
                        try:
                            clean = permitted_frame(frame, safe_tools=safe_tools)
                        except NativeRequestError as exc:
                            await client_ws.send_json({"jsonrpc": "2.0", "id": frame["id"], "error": {
                                "code": -32602, "message": str(exc)}})
                            continue
                        if clean is not None and not str(clean["id"]).startswith(relay_id_prefix):
                            if clean["method"] in READINESS or clean["method"] in ("session.resume", "session.transcript"):
                                if len(pending) >= 16:
                                    break
                                track(clean, clean["id"], clean["method"], clean["params"].get("session_id"))
                            await owner_ws.send_json(clean)
                        elif isinstance(frame, dict) and type(frame.get("id")) in (str, int):
                            await client_ws.send_json({"jsonrpc": "2.0", "id": frame["id"], "error": {
                                "code": -32601, "message": "当前云端会话未开放这项操作。"}})

                async def project(packet, request):
                    client_id, method, sid, projection = request
                    if method=="owner-rpc":
                        from .native_control import public_result
                        sanitized={"jsonrpc":"2.0","id":client_id}
                        try:
                            if "error" in packet:
                                sanitized["error"]=public_result(packet["error"])
                            else:
                                sanitized["result"]=public_result(packet.get("result"))
                        except ValueError:
                            sanitized["error"]={"code":-32000,"message":"返回内容过深。"}
                        await client_ws.send_json(sanitized)
                        return
                    if method in READINESS:
                        await client_ws.send_json(readiness_response(packet, client_id, method))
                        return
                    reply = {"jsonrpc": "2.0", "id": client_id}
                    try:
                        result = packet.get("result")
                        if projection is None and "error" in packet:
                            reply["error"] = packet["error"]
                        elif not isinstance(result, dict):
                            raise ValueError("invalid response")
                        elif method == "session.transcript":
                            reply["result"] = visible_page(result)
                        else:
                            if projection is None:
                                projection = ResumeProjection.begin(sid, result)
                                page = projection.request() if projection else None
                            else:
                                page = projection.accept(result)
                            if page is not None:
                                # Same lease, same owner socket, never a caller-supplied cursor.
                                track(page, client_id, method, sid, projection)
                                await owner_ws.send_json(page)
                                return
                            reply["result"] = projection.finish() if projection else result
                    except ValueError:
                        reply["error"] = {"code": -32000, "message": "会话历史暂时不可用，请重新打开此会话"}
                    await client_ws.send_str(json.dumps(reply, ensure_ascii=False, separators=(",", ":")))

                async def to_client():
                    async for message in owner_ws:
                        if message.type != WSMsgType.TEXT or not await asyncio.to_thread(lease.allowed):
                            break
                        if relay_id_prefix in message.data:
                            packet = json.loads(message.data)
                            response_id = packet.get("id") if isinstance(packet, dict) else None
                            if isinstance(response_id, str) and response_id.startswith(relay_id_prefix):
                                request = pending.pop(response_id, None)
                                if request is not None:
                                    await project(packet, request)
                                continue
                        await client_ws.send_str(message.data)

                tasks = [asyncio.create_task(work) for work in (to_owner(), to_client(), lease.wait_until_revoked())]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    if owner is not None:
                        await owner.close()
                    await client_ws.close(code=1008, message=b"Lease ended")
                return client_ws

    @web.middleware
    async def trace_read(request, handler):
        if request.path not in READ_PATHS or os.getenv("PA_E7_READ_METRICS")!="1":
            return await handler(request)
        try:
            response=await handler(request)
        except Exception as exc:
            print("native_read",request.path,type(exc).__name__,getattr(exc,"status",0),flush=True)
            raise
        print("native_read",request.path,response.status,flush=True)
        return response

    app = web.Application(client_max_size=131072, logger=None, middlewares=[trace_read])
    app.router.add_get("/api/ws", websocket)
    for route in READ_PATHS:
        app.router.add_get(route, read)
    return app


def main():
    from aiohttp import web
    from .ipc import AuthorityClient

    parser = argparse.ArgumentParser()
    parser.add_argument("--authority-socket", required=True)
    parser.add_argument("--registration-socket", required=True)
    parser.add_argument("--helper-uid", required=True, type=int)
    parser.add_argument("--account", required=True)
    parser.add_argument("--safe-tools", action="store_true")
    parser.add_argument("--owner-access", type=Path)
    parser.add_argument("--upstream", required=True)
    parser.add_argument("--upstream-socket", required=True, type=Path)
    parser.add_argument("--port", required=True, type=int)
    args = parser.parse_args()
    authority = AuthorityClient(args.authority_socket)
    grants = NativeGrants(authority.device_active)
    if not args.upstream_socket.is_absolute():
        parser.error("--upstream-socket must be an absolute local socket path")
    owner_access = None
    if args.owner_access:
        from .native_control import OwnerAccess
        from .native_workspace import NativeWorkspace
        from deploy.native_desktop_session import read_config
        config = read_config(args.owner_access)
        if not args.safe_tools or config["gateway_transport"]["gateway_socket"] != str(args.upstream_socket):
            parser.error("owner controls need the authenticated workspace")
        owner_access = OwnerAccess(config, local=NativeWorkspace(config))
    app = native_application(args.upstream, grants, upstream_socket=args.upstream_socket, safe_tools=args.safe_tools,
                             owner_access=owner_access)

    async def registration(_):
        server = await asyncio.start_unix_server(lambda r, w: register_local(r, w, grants, args.account, args.helper_uid),
                                                 path=args.registration_socket, limit=4096)
        os.chmod(args.registration_socket, 0o600)
        try:
            yield
        finally:
            server.close()
            await server.wait_closed()
            Path(args.registration_socket).unlink(missing_ok=True)

    app.cleanup_ctx.append(registration)
    web.run_app(app, host="127.0.0.1", port=args.port, access_log=None, print=None)


if __name__ == "__main__":
    main()
