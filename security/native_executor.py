"""Limited process execution for already confirmed, single-workspace operations."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import selectors
import signal
import subprocess
import time


@contextmanager
def process(root,cwd,command,interactive=False,extra=None,readonly=False):
    runner=Path(__file__).with_name("native_child.py").absolute()
    root=Path(root).resolve(strict=True)
    if not Path(cwd).resolve(strict=True).is_relative_to(root):
        raise ValueError()
    env={"PATH":"/usr/bin:/bin","HOME":str(root),"WORKSPACE":str(root),"LANG":"C.UTF-8","LC_ALL":"C.UTF-8",
         "TMPDIR":str(root),"PYTHONDONTWRITEBYTECODE":"1","PYTHONNOUSERSITE":"1","TERM":"dumb",
         "GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":"/dev/null","GIT_TERMINAL_PROMPT":"0",
         "GIT_ATTR_NOSYSTEM":"1","GIT_NO_LAZY_FETCH":"1","GIT_OPTIONAL_LOCKS":"0","GIT_PAGER":"cat"}
    if extra:
        env.update(extra)
    proc=subprocess.Popen(["/usr/bin/python3","-I","-B","-S",str(runner),str(root),"ro" if readonly else "rw",*command],cwd=cwd,env=env,
                 stdin=subprocess.PIPE if interactive else subprocess.DEVNULL,stdout=subprocess.PIPE,
                 stderr=subprocess.DEVNULL if interactive else subprocess.STDOUT,close_fds=True,start_new_session=True)
    try:
        yield proc
    finally:
        try:
            os.killpg(proc.pid,signal.SIGKILL)
        except ProcessLookupError:
            pass
        if proc.stdin is not None:
            proc.stdin.close()
        proc.stdout.close()
        proc.wait(timeout=2)


def run(root,cwd,command,*,timeout=14,limit=160000,extra=None,readonly=False):
    with process(root,cwd,command,extra=extra,readonly=readonly) as proc,selectors.DefaultSelector() as poll:
        poll.register(proc.stdout,selectors.EVENT_READ)
        end=time.monotonic()+timeout
        result=bytearray()
        while True:
            left=end-time.monotonic()
            if left<=0 or not poll.select(left):
                raise TimeoutError()
            part=os.read(proc.stdout.fileno(),8192)
            if not part:
                break
            result.extend(part)
            if len(result)>limit:
                raise ValueError("output too large")
        status=proc.wait(timeout=max(.05,end-time.monotonic()))
        if status==125 and b"ISOLATION_UNAVAILABLE" in result:
            raise PermissionError()
        return status,result.decode("utf8","replace")


def mcp_exchange(root,command,method,params):
    from .native_control import encode,load_json
    with process(root,root,command,True) as proc,selectors.DefaultSelector() as poll:
        os.set_blocking(proc.stdin.fileno(),False)
        poll.register(proc.stdout,selectors.EVENT_READ)
        end=time.monotonic()+14
        buf=bytearray()
        received=0
        def send(packet):
            line=encode(dict(packet,jsonrpc="2.0"))+b"\n"
            if len(line)>65536:
                raise ValueError()
            import select
            while line:
                left=end-time.monotonic()
                if left<=0 or not select.select([], [proc.stdin], [], left)[1]:
                    raise TimeoutError()
                line=line[os.write(proc.stdin.fileno(),line[:4096]):]
        def invoke(i,name,payload):
            nonlocal received
            send(dict(id=i,method=name,params=payload))
            while time.monotonic()<end:
                while b"\n" not in buf:
                    if not poll.select(max(0,end-time.monotonic())):
                        raise TimeoutError()
                    part=os.read(proc.stdout.fileno(),8192)
                    received+=len(part)
                    if not part or received>220000:
                        raise ValueError()
                    buf.extend(part)
                raw,_,rest=buf.partition(b"\n")
                buf[:]=rest
                answer=load_json(raw)
                if not isinstance(answer,dict) or answer.get("jsonrpc")!="2.0":
                    raise ValueError()
                if "method" in answer:
                    if "id" in answer:
                        send(dict(id=answer["id"],error={"code":-32601,"message":"Unsupported"}))
                    continue
                if answer.get("id")!=i or type(answer.get("result")) is not dict:
                    raise ValueError()
                return answer["result"]
            raise TimeoutError()
        info=invoke(1,"initialize",{"protocolVersion":"2025-06-18","capabilities":{},
                  "clientInfo":{"name":"xiaotuan","version":"1"}})
        if info.get("protocolVersion") not in ("2024-11-05","2025-03-26","2025-06-18","2025-11-25"):
            raise ValueError()
        send({"method":"notifications/initialized","params":{}})
        return invoke(2,method,params)
