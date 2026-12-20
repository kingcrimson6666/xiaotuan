"""Narrow, authenticated Unix transport for the approval authority."""

import argparse
import json
import os
from pathlib import Path
import socket
import socketserver
import struct
import threading


METHODS = frozenset({
    "register_device", "device_active", "paused", "device_state", "propose", "list_approvals", "approval",
    "decide", "controls", "activity", "restore_binding", "workspace_tool",
})
MAX_REQUEST = 131072
MAX_RESPONSE = 2097152


class AuthorityUnavailable(OSError):
    status = 503

    def __init__(self):
        super().__init__("权限服务暂不可用")


class AuthorityError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def dispatch(service, request, *, restore_binding=None):
    if not isinstance(request, dict) or not isinstance(request.get("method"), str):
        return {"status": 400, "error": "权限请求无效"}
    method = request["method"]
    if method not in METHODS:
        return {"status": 404, "error": "权限接口不存在"}
    args, kwargs = request.get("args"), request.get("kwargs")
    if not isinstance(args, list) or not isinstance(kwargs, dict):
        return {"status": 400, "error": "权限参数无效"}
    if method == "restore_binding":
        return {"status": 400, "error": "权限参数无效"} if args or kwargs else {"value": restore_binding}
    if restore_binding:
        if method in ("propose", "decide", "controls", "workspace_tool"):
            return {"status": 409, "error": "恢复检查期间暂停审批变更和执行"}
        if method == "register_device":
            method = "device_active"
        if method in ("approval", "list_approvals"):
            kwargs = {**kwargs, "read_only": True}
    try:
        return {"value": getattr(service, method)(*args, **kwargs)}
    except Exception as exc:
        status = getattr(exc, "status", 400 if isinstance(exc, (TypeError, KeyError, ValueError)) else 503)
        if not isinstance(status, int) or not 400 <= status < 500:
            return {"status": 503, "error": "权限服务暂不可用"}
        message = str(exc) if hasattr(exc, "status") else "权限参数无效"
        return {"status": status, "error": message[:180]}


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode() + b"\n"


def runtime_request(service, account, data):
    """The peer can invoke only a pre-authorized call on its fixed account."""
    if not isinstance(data,dict) or set(data) != {"session","name","args"} or service.tools is None:
        return {"status":403,"error":"工具调用未获许可"}
    try:
        if data["name"] == "_turn_scope" and data["args"] == {}:
            return {"value":service.tools.turn_scope(account, data["session"])}
        return {"value":service.tools.invoke(account, data["session"], data["name"], data["args"])}
    except Exception as error:
        from .contracts import SecurityError
        if isinstance(error, SecurityError):
            return {"status":error.status,"error":str(error)}
        return {"status":503,"error":"工具服务暂不可用"}


def create_server(path, product_uid, service, *, restore_binding=None, runtime_account=None):
    if not hasattr(socket, "SO_PEERCRED"):
        raise RuntimeError("权限服务需要 Linux 对端身份校验")

    class Server(socketserver.ThreadingUnixStreamServer):
        daemon_threads = True
        request_queue_size = 32
        requests_limit = threading.BoundedSemaphore(20)

        def process_request(self, connection, address):
            # Queue short bursts while preserving the hard handler limit.
            if not self.requests_limit.acquire(timeout=0.5):
                self.shutdown_request(connection)
                return
            try:
                super().process_request(connection, address)
            except BaseException:
                self.requests_limit.release()
                raise

        def process_request_thread(self, connection, address):
            try:
                super().process_request_thread(connection, address)
            finally:
                self.requests_limit.release()

        def verify_request(self, connection, _):
            try:
                credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                _, uid, _ = struct.unpack("3i", credentials)
                return uid == product_uid
            except OSError:
                return False

    class Handler(socketserver.StreamRequestHandler):
        timeout = 5

        def handle(self):
            try:
                line = self.rfile.readline(MAX_REQUEST + 1)
                if len(line) > MAX_REQUEST or not line.endswith(b"\n"):
                    return
                from .tool_protocol import strict_loads
                request = strict_loads(line)
                if runtime_account is not None:
                    if restore_binding is not None:
                        return
                    data = encode(runtime_request(service, runtime_account, request))
                else:
                    data = encode(dispatch(service, request, restore_binding=restore_binding))
                self.wfile.write(data if len(data) <= MAX_RESPONSE else
                                 encode({"status": 503, "error": "权限响应超出限制"}))
            except (OSError, ValueError):
                return

    if runtime_account is not None:
        # This directory stays mounted inside the running VM when authority
        # restarts. Rebind only our own abandoned listener, never a live peer.
        import stat
        socket_path = Path(path)
        if socket_path.exists() or socket_path.is_symlink():
            info = socket_path.lstat()
            if info.st_uid != os.geteuid() or not stat.S_ISSOCK(info.st_mode):
                raise PermissionError("unexpected tool socket")
            with socket.socket(socket.AF_UNIX) as probe:
                probe.settimeout(.4)
                try:
                    probe.connect(str(socket_path))
                except ConnectionRefusedError:
                    if socket_path.lstat().st_ino != info.st_ino:
                        raise PermissionError("socket changed") from None
                    socket_path.unlink()
                else:
                    raise OSError("listener already active")
    return Server(str(path), Handler)


class AuthorityClient:
    def __init__(self, path):
        self.path = str(path)

    def __getattr__(self, method):
        if method not in METHODS:
            raise AttributeError(method)

        def call(*args, **kwargs):
            payload = encode({"method": method, "args": args, "kwargs": kwargs})
            if len(payload) > MAX_REQUEST:
                raise AuthorityError(413, "权限请求过大")
            if not hasattr(socket, 'AF_UNIX'):
                raise AuthorityUnavailable()
            try:
                with socket.socket(socket.AF_UNIX) as connection:
                    connection.settimeout(5)
                    connection.connect(self.path)
                    connection.sendall(payload)
                    with connection.makefile("rb") as stream:
                        data = stream.readline(MAX_RESPONSE + 1)
                if len(data) > MAX_RESPONSE or not data.endswith(b"\n"):
                    raise AuthorityUnavailable()
                result = json.loads(data)
            except (OSError, ValueError) as exc:
                raise AuthorityUnavailable() from exc
            if not isinstance(result, dict):
                raise AuthorityUnavailable()
            if "status" in result:
                raise AuthorityError(result["status"], result["error"])
            if "value" not in result:
                raise AuthorityUnavailable()
            return result["value"]

        return call


def main():
    from .service import SecurityService

    parser = argparse.ArgumentParser()
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--socket", required=True, type=Path)
    parser.add_argument("--product-uid", required=True, type=int)
    parser.add_argument("--socket-gid", required=True, type=int)
    parser.add_argument("--source-socket", type=Path)
    parser.add_argument("--source-fence", type=Path)
    parser.add_argument("--tool-socket", type=Path)
    parser.add_argument("--compute-socket", type=Path)
    parser.add_argument("--reference-socket", type=Path)
    parser.add_argument("--reference-catalogue", type=Path)
    parser.add_argument("--detector-socket",type=Path)
    parser.add_argument("--outlook-socket",type=Path)
    parser.add_argument("--trial-socket",type=Path)
    parser.add_argument("--form-socket",type=Path)
    parser.add_argument("--runtime-uid", type=int)
    parser.add_argument("--runtime-gid", type=int)
    parser.add_argument("--runtime-account")
    parser.add_argument("--restore-manifest", type=Path,
                        help="恢复部署前必须提供工作区和独立可信水位的操作清单")
    options = parser.parse_args()
    if (options.source_socket is None) != (options.source_fence is None):
        parser.error("关联事项核验需要同时配置套接字与工作区锁")
    if os.geteuid() in (0, options.product_uid) or options.product_uid <= 0:
        raise SystemExit("权限服务和产品必须使用不同的非 root 身份")
    os.umask(0o077)
    restore_binding = None
    if options.restore_manifest is not None:
        from .contracts import SecurityError
        from .restore import verify_manifest
        try:
            restore_binding = verify_manifest(options.restore_manifest, options.database)
        except SecurityError:
            raise SystemExit("恢复水位未通过核对，外部执行保持关闭") from None
    source_guard = None
    if options.source_socket is not None:
        from .source_guard import SourceGuard
        source_guard = SourceGuard(options.source_socket, options.source_fence, options.product_uid)
    enable = options.tool_socket is not None and restore_binding is None
    if enable and (not options.runtime_uid or not options.runtime_gid or not options.runtime_account
                   or options.runtime_uid in (options.product_uid, os.geteuid())
                   or options.runtime_uid <= 0 or options.runtime_gid <= 0 or not options.tool_socket.is_absolute()):
        parser.error("工具通道需要绑定独立的运行用户、组和账号")
    executors={}
    if enable and options.reference_socket:
        from .sources import catalogue, SourceClient
        if not options.reference_catalogue:
            parser.error("需配置公开来源目录")
        executors["reference"]=SourceClient(options.reference_socket,catalogue(options.reference_catalogue))
    if enable and options.compute_socket:
        from .compute import ComputeClient
        executors["compute"]=ComputeClient(options.compute_socket)
    deliveries={}
    detector=None
    if enable:
        from .risk import Client as Detector
        from .grant_server import Client as Connector
        from .deliveries import GRAPH, CAPTURE, FORM
        if not options.detector_socket or not options.detector_socket.is_absolute():
            parser.error("工具模式需要独立安全检测服务")
        detector=Detector(options.detector_socket)
        for k,path in ((GRAPH,options.outlook_socket),(CAPTURE,options.trial_socket),(FORM,options.form_socket)):
            if path:
                if not path.is_absolute():
                    parser.error("需使用独立执行器的绝对地址")
                deliveries[k]=Connector(path)
    service = SecurityService(options.database, source_guard=source_guard, tools=executors or enable,
                              deliveries=deliveries,detector=detector)
    with create_server(options.socket, options.product_uid, service, restore_binding=restore_binding) as server:
        os.chown(options.socket, -1, options.socket_gid)
        os.chmod(options.socket, 0o660)

        def run_queue():
            pause = threading.Event()
            while True:
                try:
                    service.run_once()
                except Exception:
                    # Keep approval available. The ledger preserves an uncertain execution for reconciliation.
                    pause.wait(1)
                pause.wait(0.2)

        if restore_binding is None:
            threading.Thread(target=run_queue, daemon=True).start()
        if enable:
            with create_server(options.tool_socket,options.runtime_uid,service,
                               runtime_account=options.runtime_account) as runtime:
                os.chown(options.tool_socket,-1,options.runtime_gid)
                os.chmod(options.tool_socket,0o660)
                threading.Thread(target=runtime.serve_forever,daemon=True).start()
                try:
                    server.serve_forever()
                finally:
                    runtime.shutdown()
            return
        server.serve_forever()


if __name__ == "__main__":
    main()
