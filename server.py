"""Personal Agent private, same-origin web client and product API."""
import argparse
import http.cookies
import json
import logging
import mimetypes
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from security.devices import DeviceCredentials, credential_digest
from security.http import dispatch_security


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class ProductHTTP(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32


def make_server(address, store, engine, accounts, static, *, security=None, device_tokens=None, tool_accounts=()):
    sessions = {}
    lock = threading.Lock()
    credentials = DeviceCredentials(accounts, device_tokens, security)

    def active_session(key):
        with lock:
            session = sessions.get(key)
        if session and session[1] > time.time() and credentials.active(session[0]):
            return session[0]
        return None

    class Handler(BaseHTTPRequestHandler):
        server_version = "PersonalAgent/1"

        def log_message(self, *args):
            pass

        def respond(self, status, value, cookie=None):
            data = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def dispatch(self):
            uri = urlsplit(self.path)
            parts = [unquote(p) for p in uri.path.split("/") if p]
            method = self.command
            if not parts or parts[0] != "v1":
                if method != "GET":
                    raise ApiError(405, "请求方法无效")
                filename = {"/": "index.html", "/index.html": "index.html",
                            "/static/transfer.js":"transfer.js",
                            "/static/app.js": "app.js", "/static/style.css": "style.css"}.get(uri.path)
                if not filename or not (static / filename).is_file():
                    raise ApiError(404, "页面不存在")
                data = (static / filename).read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", (mimetypes.guess_type(filename)[0] or "text/plain") + "; charset=utf-8")
                self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; style-src 'self' 'unsafe-inline'")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            body = {}
            if method != "GET":
                origin = self.headers.get("Origin")
                if origin and (urlsplit(origin).netloc != self.headers.get("Host") or
                               urlsplit(origin).scheme not in {"http","https"}):
                    raise ApiError(403, "来源无效")
                size = int(self.headers.get("Content-Length", 0))
                if size < 0 or size > 131072:
                    raise ApiError(413, "消息过大")
                if size:
                    if self.headers.get_content_type() != "application/json":
                        raise ApiError(415, "需要 JSON")
                    body = json.loads(self.rfile.read(size))
                    if not isinstance(body, dict):
                        raise ApiError(400, "参数格式无效")
            if parts == ["v1","login"] and method == "POST":
                token = body.get("token", "")
                identity = credentials.resolve(token)
                if not identity:
                    raise ApiError(401, "登录凭证无效")
                value = secrets.token_urlsafe(32)
                with lock:
                    now = time.time()
                    for key in [k for k,v in sessions.items() if v[1] <= now]:
                        sessions.pop(key)
                    sessions[credential_digest(value)] = (identity, now + 86400)
                self.respond(200, {"account": identity.account}, "pa_session="+value+"; HttpOnly; Path=/; SameSite=Strict; Max-Age=86400")
                return
            cookies = http.cookies.SimpleCookie(self.headers.get("Cookie",""))
            cookie = cookies.get("pa_session")
            key = credential_digest(cookie.value if cookie else "")
            owner = active_session(key)
            if owner is None:
                raise ApiError(401, "请登录")
            account = owner.account
            if parts == ["v1","logout"] and method == "POST":
                with lock:
                    sessions.pop(key, None)
                self.respond(200, {}, "pa_session=; HttpOnly; Path=/; SameSite=Strict; Max-Age=0")
                return
            p = parts[1:]
            query = parse_qs(uri.query)
            resume_id = self.headers.get("Last-Event-ID") if p == ["events"] else None
            after = int(resume_id or query.get("after", [0])[0])
            limit = min(500, max(1,int(query.get("limit", [100])[0])))
            status = 200
            enabled = security is not None and owner.device_id and account in tool_accounts
            if p and p[0] == "tools":
                if not enabled:
                    raise ApiError(403,"当前工作区没有开通工具")
                if method=="GET" and p==["tools","library"] and set(query)<={"offset"}:
                    offsets = query.get("offset",["0"])
                    if len(offsets)!=1 or not offsets[0].isascii() or not offsets[0].isdigit():
                        raise ApiError(400,"工作区分页无效")
                    result=security.workspace_tool("library",account,owner.device_id,int(offsets[0]))
                elif method=="POST" and p==["tools","library"] and not query:
                    result=security.workspace_tool("retain",account,owner.device_id,body)
                elif method=="POST" and p==["tools","upload"] and not query:
                    result=security.workspace_tool("upload",account,owner.device_id,body)
                elif method=="GET" and len(p)==3 and p[1]=="outputs" and not query:
                    result=security.workspace_tool("outputs",account,owner.device_id,p[2])
                elif method=="GET" and len(p)==3 and p[1]=="files" and set(query)<={"offset"}:
                    result=security.workspace_tool("part",account,owner.device_id,p[2],
                                                   int(query.get("offset",["0"])[0]))
                else:
                    raise ApiError(404,"文件接口不存在")
            elif p and p[0] == "security":
                before = None
                if "before" in query:
                    values = query["before"]
                    if (method!="GET" or p[1:] not in (["approvals"],["activity"]) or "after" in query
                            or len(values)!=1 or not values[0].isascii() or not values[0].isdigit()):
                        raise ValueError("分页参数无效")
                    before = int(values[0])
                status, result = dispatch_security(security, owner, method, p[1:], body, after, limit, before)
            elif method=="GET" and p==["assistant"] and store.assistant:
                result=store.assistant.state(account)
            elif method=="POST" and p==["assistant","commands"] and store.assistant:
                result=store.assistant.command(account,body)
            elif method == "POST" and p == ["workspace","open"]:
                if engine:
                    engine.native_bindings(account)
                result = store.open(account)
                if enabled:
                    result["work_tools"]=True
                    result["work_capabilities"]=security.workspace_tool("capabilities",account,owner.device_id)
            elif method=="GET" and p==["native","bindings"]:
                result={"bindings":engine.native_bindings(account,ensure_children=True)}
            elif method=="GET" and p==["conversations","search"]:
                result=store.search_conversations(account,query.get("q",[""])[0],int(query.get("offset",[0])[0]),limit)
            elif method=="POST" and p==["workspace","pins"]:
                result=store.set_pins(account,body["ids"],initialize_only=body.get("initialize_only",False))
            elif method=="POST" and len(p)==3 and p[0]=="conversations" and p[2]=="read":
                result=store.mark_read(account,p[1],body["result_seq"])
            elif method == "POST" and p == ["conversations"]:
                result = store.create(account, body["title"])
                try:
                    engine.ensure_native(account,result["id"])
                except (OSError,RuntimeError,TimeoutError):
                    # The durable child already exists. The directory retries its
                    # deterministic gateway creation when the connection returns.
                    logging.getLogger(__name__).warning("Native child provisioning deferred for %s",result["id"])
                    result["native_pending"]=True
            elif method == "PATCH" and len(p)==2 and p[0]=="conversations":
                result = store.patch(account,p[1],body["expected_version"],title=body.get("title"),archived=body.get("archived"))
                engine.native_bindings(account)
            elif method == "GET" and len(p)==3 and p[0]=="conversations" and p[2]=="timeline":
                result = store.timeline(account,p[1],after=after,limit=limit)
                if enabled:
                    rows = [r for r in result["items"] if r.get("request_id") and
                            ((r.get("dispatch") or {}).get("status")=="completed" or r.get("role")=="assistant")]
                    if rows:
                        files = security.workspace_tool("summaries",account,owner.device_id,
                                                        list({r["request_id"] for r in rows}))
                        for row in rows:
                            if row["request_id"] in files:
                                row.update(files[row["request_id"]])
            elif method == "POST" and p == ["requests"]:
                extra={}
                if "work" in body:
                    if not enabled or body.get("materials"):
                        raise ApiError(403,"当前消息不支持工具")
                    extra["work_id"]=security.workspace_tool("prepare",account,owner.device_id,
                            body["client_request_id"],body["work"],
                            [body["entry_id"],body.get("target_id"),body.get("reply_to")],body["text"])
                result = engine.submit(account,body["client_request_id"],body["entry_id"],body["text"],
                                       target_id=body.get("target_id"),reply_to=body.get("reply_to"),
                                       timezone=body.get("timezone","UTC"),materials=body.get("materials"),**extra)
                status = 202
            elif method == "GET" and len(p)==2 and p[0]=="requests":
                result = store.request(account,p[1])
            elif method == "POST" and len(p)==3 and p[0]=="requests" and p[2]=="choice":
                result = engine.choice(account,p[1],body["dispatch_id"],body["expected_version"],target_id=body.get("target_id"),title=body.get("title"),detail=body.get("detail"),idempotency_key=body.get("idempotency_key"),restore=body.get("restore",False))
            elif method == "POST" and len(p)==3 and p[0]=="dispatches" and p[2]=="redirect":
                result = engine.redirect(account,p[1],body["target_id"],body["expected_version"],confirm=body.get("confirm",False),idempotency_key=body.get("idempotency_key"))
            elif method == "POST" and len(p)==3 and p[0]=="dispatches" and p[2]=="retry":
                result = engine.retry(account,p[1],body["expected_version"],idempotency_key=body.get("idempotency_key"))
            elif method == "GET" and len(p)==2 and p[0]=="sources":
                result = store.source(account,p[1])
            elif method == "GET" and p==["events"]:
                self.send_response(200)
                self.send_header("Content-Type","text/event-stream; charset=utf-8")
                self.send_header("Cache-Control","no-cache")
                self.end_headers()
                # End periodically to revalidate login and allow the browser to resume.
                for _ in range(30):
                    try:
                        current = active_session(key)
                    except OSError:
                        break
                    if current is None:
                        break
                    packet = store.events(account,after=after,limit=100)
                    after = packet["cursor"]
                    if packet["events"] or packet["reset"]:
                        kind = "reset" if packet["reset"] else "change"
                        data = json.dumps(packet,ensure_ascii=False)
                        self.wfile.write(f"id: {after}\nevent: {kind}\ndata: {data}\n\n".encode())
                    else:
                        self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    time.sleep(1)
                return
            else:
                raise ApiError(404,"资源不存在")
            self.respond(status,result)

        def handle_api(self):
            try:
                self.dispatch()
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):
                return
            except Exception as error:
                status = getattr(error, "status", 400 if isinstance(error,(ValueError,KeyError,TypeError)) else 500)
                self.respond(status, {"error": str(error) if status < 500 else "服务器暂时无法完成请求"})
        do_GET = do_POST = do_PATCH = handle_api
    return ProductHTTP(address, Handler)


def enable_managed_tools(config, account):
    """Opt in one registered VM without duplicating the device-token configuration."""
    protection = config.get("security", {})
    users = config.get("accounts", {})
    members = protection.get("native_relays", {})
    if (protection.get("enabled") is not True or not protection.get("socket")
            or not protection.get("router") or not account or account not in members
            or not users.get(account, {}).get("gateway_transport")
            or not any(row.get("account") == account for row in protection.get("device_tokens", []))
            or any(row.get("safe_tools") for key, row in users.items() if key != account)):
        raise ValueError("A single registered VM and its authority are required")
    users[account]["safe_tools"] = True


def main():
    from store import Store
    from engine import DEFAULT_WORKERS, Engine
    from hermes_backend import HermesBackend
    parser = argparse.ArgumentParser()
    parser.add_argument("--config",required=True)
    parser.add_argument("--managed-tools-account")
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    if args.managed_tools_account is not None:
        enable_managed_tools(config, args.managed_tools_account)
    protection = config.get("security", {})
    security = None
    if protection.get("enabled") is True:
        from security.ipc import AuthorityClient, AuthorityError
        from security.model_bridge import configure_router_environment
        configure_router_environment(protection.get("router"), os.environ)
        security = AuthorityClient(protection["socket"])
        if "restore_manifest" in protection:
            from security.contracts import SecurityError
            from security.restore import verify_workspace_manifest
            try:
                expected = verify_workspace_manifest(protection["restore_manifest"], config["database"])
                if security.restore_binding() != expected:
                    raise SecurityError(409, "权限服务未使用对应的恢复水位")
            except (OSError, AuthorityError, SecurityError):
                raise SystemExit("工作区恢复水位未通过核对") from None
    store = Store(config["database"], source_fence=protection.get("source_fence"))
    backend = HermesBackend(config)
    enabled=[name for name,settings in config["accounts"].items() if settings.get("assistant") is True]
    if enabled:
        from assistant.service import Assistant
        Assistant(store,enabled)
    for account, settings in config["accounts"].items():
        for cid in settings.get("existing_sessions", {}):
            store.register_existing(account, cid, settings.get("existing_titles", {}).get(cid, cid))
    engine = Engine(store, backend, workers=config.get("workers",DEFAULT_WORKERS))
    http = make_server(("127.0.0.1",config.get("port",18741)), store, engine,
                       {k:v["token"] for k,v in config["accounts"].items()}, Path(__file__).parent/"static",
                       security=security, device_tokens=protection.get("device_tokens"),
                       tool_accounts=backend.tool_accounts)
    engine.start()
    try:
        http.serve_forever()
    finally:
        http.server_close()
        engine.stop()


if __name__ == "__main__":
    main()
