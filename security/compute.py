"""Offline compute service. Only the authority UID may send a bounded CSV task."""
import argparse
import os
from pathlib import Path
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import time

from .contracts import SecurityError
from .ipc import encode
from .mcp_catalogue import NAME, PROVIDERS
from .tool_protocol import strict_loads, validate

MAX_INPUT = 2200000
CSV_TOOLS = ("pa_python", "pa_weekly", "pa_mcp_profile")
COMPUTE_TOOLS = CSV_TOOLS + ("pa_script", "pa_mcp_actions")
MANAGED_TOOLS = COMPUTE_TOOLS + ("pa_skill",)


def file_scope(name):
    common = ("pa_script", "pa_skill")
    return common + (CSV_TOOLS if name.lower().endswith(".csv") else ("pa_mcp_actions",))


def execute_once(task, *, cancel=None, timeout=4):
    if sys.platform!="linux" or os.geteuid()==0:
        raise SecurityError(503,"需要隔离 Linux 计算服务")
    if cancel and cancel.is_set():
        raise InterruptedError()
    body=encode(task)
    if len(body)>MAX_INPUT:
        raise SecurityError(413,"输入超限")
    with tempfile.TemporaryDirectory() as tmp:
        proc = subprocess.Popen([sys.executable,"-I","-S","-B",str(Path(__file__).with_name("compute_worker.py").resolve())],
                                cwd=tmp,env={},stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL,close_fds=True,start_new_session=True)
        deadline=time.monotonic()+timeout
        try:
            while True:
                if cancel and cancel.is_set():
                    raise InterruptedError()
                if time.monotonic()>=deadline:
                    return {"error":"timeout"}
                try:
                    out,_=proc.communicate(input=body,timeout=.10)
                    break
                except subprocess.TimeoutExpired:
                    body=None
            if proc.returncode or not out or len(out)>8193:
                return {"error":"worker_limit"}
            return strict_loads(out)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=2)


def serve_compute(path,authority_uid):
    class Server(socketserver.UnixStreamServer):
        request_queue_size=2
        def verify_request(self,conn,_):
            return struct.unpack("3i",conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]==authority_uid

    class Handler(socketserver.StreamRequestHandler):
        timeout=6
        def handle(self):
            try:
                raw=self.rfile.readline(MAX_INPUT+1)
                if not raw.endswith(b"\n") or len(raw)>MAX_INPUT:
                    return
                req=strict_loads(raw)
                if type(req) is not dict or set(req)!={"name","args","text"} or type(req["text"]) is not str:
                    return
                validate(req["name"],req["args"],COMPUTE_TOOLS)
                if req["name"] in PROVIDERS:
                    from .mcp_stdio import run
                    try:
                        response = run(req["name"], req["text"])
                    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
                        response = {"error": "provider_unavailable"}
                else:
                    response = execute_once(req)
                self.wfile.write(encode(response))
            except (ValueError,OSError,SecurityError):
                return
    return Server(str(path),Handler)


class ComputeClient:
    def __init__(self,path):
        self.path=str(path)

    def __call__(self,name,args,text):
        raw=encode({"name":name,"args":args,"text":text})
        if len(raw)>MAX_INPUT:
            raise SecurityError(413,"表格超出计算上限")
        try:
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(10)
                conn.connect(self.path)
                conn.sendall(raw)
                with conn.makefile("rb") as stream:
                    data=stream.readline(8194)
            reply = strict_loads(data)
            if name in PROVIDERS:
                if (type(reply) is not dict or set(reply) != {"result", "isolation", "provider", "method"}
                        or reply.get("isolation") != "linux-seccomp" or reply["provider"] != NAME
                        or reply["method"] != PROVIDERS[name] or type(reply["result"]) is not dict):
                    raise ValueError()
                return reply
            if type(reply) is not dict or set(reply)!={"result","isolation"} or reply["isolation"]!="linux-seccomp":
                if isinstance(reply,dict) and reply.get("error")=="calculation_rejected":
                    raise SecurityError(400,"请检查文件内容、程序语法和返回大小。仅支持离线分析。")
                raise ValueError()
            return reply
        except (OSError,ValueError):
            raise SecurityError(503,"计算未完成，未获得隔离服务回执") from None


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--socket",type=Path,required=True)
    p.add_argument("--authority-uid",type=int,required=True)
    p.add_argument("--authority-gid",type=int,required=True)
    a=p.parse_args()
    if (os.geteuid() in (0,a.authority_uid) or min(a.authority_uid,a.authority_gid)<=0
            or not a.socket.is_absolute()):
        p.error("separate unprivileged identities required")
    os.umask(0o077)
    with serve_compute(a.socket,a.authority_uid) as server:
        os.chown(a.socket,-1,a.authority_gid)
        os.chmod(a.socket,0o660)
        try:
            server.serve_forever()
        finally:
            a.socket.unlink(missing_ok=True)


if __name__=="__main__":
    main()
