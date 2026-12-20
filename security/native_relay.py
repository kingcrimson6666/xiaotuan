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
    "session.list": {"limit", "offset"},
    "session.create": {"request_id", "title"},
    "session.resume": {"session_id", "defer_history", "omit_messages"},
    "session.events.since": {"session_id", "replay_epoch", "last_sequence", "last_seen"},
    "session.status": {"session_id"},
    "session.transcript": {"session_id", "after", "limit", "before"},
    "session.control.read": {"session_id"},
    "prompt.submit": {"session_id", "submission_id", "text", "expected_sequence"},
    "prompt.interrupt": {"session_id", "submission_id"},
}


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
        clean.update(source="desktop", toolsets=["pa_safe"] if safe_tools else [])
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


def native_application(upstream, grants, *, upstream_socket=None, safe_tools=False):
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
                        clean = permitted_frame(frame, safe_tools=safe_tools)
                        if clean is not None and not str(clean["id"]).startswith(relay_id_prefix):
                            if clean["method"] in READINESS or clean["method"] in ("session.resume", "session.transcript"):
                                if len(pending) >= 16:
                                    break
                                track(clean, clean["id"], clean["method"], clean["params"].get("session_id"))
                            await owner_ws.send_json(clean)
                        elif isinstance(frame, dict) and type(frame.get("id")) in (str, int):
                            await client_ws.send_json({"jsonrpc": "2.0", "id": frame["id"], "error": {
                                "code": -32601, "message": "原生动作超出试用权限"}})

                async def project(packet, request):
                    client_id, method, sid, projection = request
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
    parser.add_argument("--upstream", required=True)
    parser.add_argument("--upstream-socket", required=True, type=Path)
    parser.add_argument("--port", required=True, type=int)
    args = parser.parse_args()
    authority = AuthorityClient(args.authority_socket)
    grants = NativeGrants(authority.device_active)
    if not args.upstream_socket.is_absolute():
        parser.error("--upstream-socket must be an absolute local socket path")
    app = native_application(args.upstream, grants, upstream_socket=args.upstream_socket, safe_tools=args.safe_tools)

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
