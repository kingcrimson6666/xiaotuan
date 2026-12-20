"""Bounded Linux peer-credential RPC for single-purpose services, no method reflection."""
import os
from pathlib import Path
import socket
import socketserver
import stat
import struct
import threading

from .contracts import SecurityError
from .ipc import encode
from .tool_protocol import strict_loads


def serve(path, uids, handler, *, limit=131072, parallel=4):
    if not hasattr(socket,"SO_PEERCRED") or not uids:
        raise RuntimeError("Linux peer credentials required")
    path=Path(path)
    if path.exists():
        info=path.lstat()
        if info.st_uid!=os.geteuid() or not stat.S_ISSOCK(info.st_mode):
            raise PermissionError()
        with socket.socket(socket.AF_UNIX) as probe:
            probe.settimeout(0.4)
            try:
                probe.connect(str(path))
            except ConnectionRefusedError:
                path.unlink()
            else:
                raise OSError("Socket in use")

    class Server(socketserver.ThreadingUnixStreamServer):
        daemon_threads=True
        slots=threading.BoundedSemaphore(parallel)
        request_queue_size=24

        def verify_request(self, conn, _):
            uid=struct.unpack("3i",conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]
            return uid in uids and self.slots.acquire(timeout=0.5)

        def process_request_thread(self,*args):
            try:
                super().process_request_thread(*args)
            finally:
                self.slots.release()

        def handle_error(self, *args):
            pass

    class Handler(socketserver.StreamRequestHandler):
        timeout=5
        def handle(self):
            try:
                data=self.rfile.readline(limit+1)
                if not data.endswith(b"\n") or len(data)>limit:
                    return
                request=strict_loads(data)
                if not isinstance(request,dict):
                    return
                result=encode({"value":handler(request)})
                if len(result)<=limit:
                    self.wfile.write(result)
            except SecurityError as error:
                self.wfile.write(encode({"status":403 if 400<=error.status<500 else 503}))
            except Exception:
                return

    return Server(str(path),Handler)


def call(path, request, *, limit=131072, timeout=3):
    if not hasattr(socket, 'AF_UNIX'):
        raise SecurityError(503,"安全执行服务暂不可用")
    try:
        raw=encode(request)
        if len(raw)>limit:
            raise ValueError()
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(timeout)
            conn.connect(str(path))
            conn.sendall(raw)
            with conn.makefile("rb") as stream:
                data=stream.readline(limit+1)
        if len(data)>limit or not data.endswith(b"\n"):
            raise ValueError()
        reply=strict_loads(data)
        if not isinstance(reply,dict) or set(reply)!={"value"}:
            if reply=={"status":403}:
                raise SecurityError(403,"受控操作未获许可")
            raise ValueError()
        return reply["value"]
    except (OSError,ValueError,TypeError,RecursionError):
        raise SecurityError(503,"安全执行服务暂不可用") from None


def run(path, uids, group, handler, **kwargs):
    if (not path.is_absolute() or os.geteuid()==0 or os.geteuid() in uids or min(*uids,group)<=0):
        raise SystemExit("separate unprivileged identities required")
    os.umask(0o077)
    with serve(path,uids,handler,**kwargs) as service:
        os.chown(path,-1,group)
        os.chmod(path,0o660)
        try:
            service.serve_forever()
        finally:
            path.unlink(missing_ok=True)
