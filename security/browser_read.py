"""One-shot read-only Chromium pipe driver. No debug port and no caller-supplied commands."""
import base64
import contextlib
import fcntl
import json
import os
from pathlib import Path
import select
import signal
import socket
import sys
import time
from urllib.parse import urlsplit


BINARY = "/usr/lib/chromium/chromium"
LIMIT = 1 << 20
POLICY = ("default-src 'none'; script-src 'unsafe-inline'; img-src 'self'; "
          "connect-src 'none'; frame-src 'none'; object-src 'none'; frame-ancestors 'none'; "
          "base-uri 'none'; form-action 'none'; worker-src 'none'; "
          "sandbox allow-scripts allow-same-origin")
READ = """(() => {
 const t=document.body?.innerText??'';
 return {location:location.href,ready:!!document.querySelector('[data-ready="yes"]'),
   text:t.slice(0,5500),truncated:t.length>5500,done:document.readyState==='complete'};
})()"""


def require(value):
    if not value:
        raise ValueError("browser state unavailable")


def read_request(raw):
    task=json.loads(raw)
    require(isinstance(task,dict) and set(task)=={"kind","html","url","dynamic"} and task["kind"]=="read")
    require(type(task["dynamic"]) is bool and isinstance(task["html"],str) and
            0<len(task["html"].encode("utf8"))<=LIMIT//2)
    url=urlsplit(task["url"])
    require(url.scheme=="https" and url.netloc==url.hostname and not url.fragment and
            len(task["url"])<2049 and not any(ord(c)<32 for c in task["url"]))
    return task


def private_pipe():
    read, write=os.pipe()
    try:
        return tuple(fcntl.fcntl(fd,fcntl.F_DUPFD_CLOEXEC,8) for fd in (read,write))
    finally:
        os.close(read)
        os.close(write)


@contextlib.contextmanager
def launch():
    require(sys.platform=="linux" and os.geteuid()>0 and os.environ["PA_CHROMIUM"]==BINARY)
    require(all(iface=="lo" for _,iface in socket.if_nameindex()))
    # A fresh directory is created by the trusted parent and removed after reaping.
    profile=Path(os.environ["PA_PROFILE"])
    require(profile.parent==Path.cwd() and profile.name=="profile" and not profile.exists())
    cmd=[BINARY,"--headless","--remote-debugging-pipe","--user-data-dir="+str(profile),
         "--disable-background-networking","--disable-gpu","--disable-dev-shm-usage","--disable-breakpad",
         "--disable-extensions","--no-first-run","--disable-sync","--no-default-browser-check",
         "--deny-permission-prompts","--disable-component-update","--disable-default-apps",
         "--host-resolver-rules=MAP * ~NOTFOUND","--no-proxy-server","--window-size=920,660",
         "--lang=zh-CN","--disk-cache-size=1","--media-cache-size=1","--js-flags=--max-old-space-size=48",
         "about:blank"]
    in_r,in_w=private_pipe()
    out_r,out_w=private_pipe()
    actions=[(os.POSIX_SPAWN_OPEN,i,"/dev/null",os.O_RDWR,0) for i in (0,1,2)]
    actions.extend([(os.POSIX_SPAWN_DUP2,in_r,3),(os.POSIX_SPAWN_DUP2,out_w,4)])
    pid=None
    try:
        pid=os.posix_spawn(BINARY,cmd,os.environ,file_actions=actions)
        os.close(in_r)
        os.close(out_w)
        os.set_blocking(in_w,False)
        yield out_r,in_w
    finally:
        for fd in (in_w,out_r):
            os.close(fd)
        if pid:
            for _ in range(50):
                if os.waitpid(pid,os.WNOHANG)[0]:
                    break
                time.sleep(.02)
            else:
                os.kill(pid,signal.SIGKILL)
                os.waitpid(pid,0)


class Page:
    def __init__(self,pipes,task):
        self.reader,self.writer=pipes
        self.task=task
        self.session=None
        self.target=None
        self.frame=None
        self.sequence=0
        self.data=bytearray()
        self.deadline=time.monotonic()+27
        self.fulfilled=False
        self.blocked=0
        self.pending=set()

    def remaining(self):
        duration=self.deadline-time.monotonic()
        if duration<=0:
            raise TimeoutError()
        return duration

    def send(self,method,params=None,*,root=False):
        self.sequence+=1
        require(self.sequence<=2048)
        msg={"id":self.sequence,"method":method,"params":params or {}}
        if not root and self.session:
            msg["sessionId"]=self.session
        blob=memoryview(json.dumps(msg,separators=(",",":")).encode()+b"\0")
        while blob:
            if not select.select([],[self.writer],[],self.remaining())[1]:
                raise TimeoutError()
            n=os.write(self.writer,blob)
            require(n>0)
            blob=blob[n:]
        return self.sequence

    def receive(self):
        while b"\0" not in self.data:
            if not select.select([self.reader],[],[],self.remaining())[0]:
                raise TimeoutError()
            chunk=os.read(self.reader,32768)
            require(chunk and len(self.data)+len(chunk)<=LIMIT)
            self.data.extend(chunk)
        idx=self.data.index(0)
        result=json.loads(self.data[:idx])
        del self.data[:idx+1]
        require(type(result) is dict)
        return result

    def event(self,packet):
        method=packet.get("method")
        params=packet.get("params",{})
        if method in ("Page.windowOpen","Page.javascriptDialogOpening","Page.fileChooserOpened",
                      "Browser.downloadWillBegin","Inspector.targetCrashed","Inspector.detached"):
            raise ValueError("refused navigation")
        if method=="Target.targetCreated":
            info=params["targetInfo"]
            require(info["type"] not in ("page","worker","service_worker","shared_worker")
                    or info["targetId"]==self.target)
        if method=="Fetch.requestPaused":
            require(packet.get("sessionId")==self.session)
            req=params["request"]
            rid=params["requestId"]
            if (not self.fulfilled and params.get("frameId")==self.frame and
                    params.get("resourceType")=="Document" and req["method"]=="GET"
                    and req["url"]==self.task["url"]):
                self.fulfilled=True
                body=base64.b64encode(self.task["html"].encode()).decode("ascii")
                headers={"Content-Type":"text/html; charset=utf-8","Content-Security-Policy":POLICY,
                         "Cache-Control":"no-store","Referrer-Policy":"no-referrer",
                         "X-Content-Type-Options":"nosniff"}
                action=self.send("Fetch.fulfillRequest",{"requestId":rid,"responseCode":200,"body":body,
                                     "responseHeaders":[{"name":k,"value":v} for k,v in headers.items()]})
            else:
                self.blocked+=1
                action=self.send("Fetch.failRequest",{"requestId":rid,"errorReason":"BlockedByClient"})
            self.pending.add(action)

    def call(self,method,params=None,*,root=False):
        seq=self.send(method,params,root=root)
        while True:
            self.remaining()
            msg=self.receive()
            if "id" not in msg:
                self.event(msg)
                continue
            require("error" not in msg)
            if msg["id"] in self.pending:
                self.pending.remove(msg["id"])
                continue
            require(msg["id"]==seq)
            return msg["result"]

    def pages(self):
        targets=self.call("Target.getTargets",root=True)["targetInfos"]
        return [t for t in targets if t["type"]=="page"]

    def read(self):
        for _ in range(120):
            pages=self.pages()
            if pages:
                break
            time.sleep(.03)
        require(len(pages)==1 and pages[0]["url"] in ("","about:blank"))
        self.target=pages[0]["targetId"]
        self.call("Target.setDiscoverTargets",{"discover":True},root=True)
        self.call("Browser.setDownloadBehavior",{"behavior":"deny","eventsEnabled":True},root=True)
        attached=self.call("Target.attachToTarget",{"targetId":self.target,"flatten":True},root=True)
        self.session=attached["sessionId"]
        self.call("Page.enable")
        self.call("Page.setInterceptFileChooserDialog",{"enabled":True})
        self.call("Network.setBypassServiceWorker",{"bypass":True})
        self.call("Fetch.enable",{"patterns":[{"urlPattern":"*","requestStage":"Request"}]})
        self.frame=self.call("Page.getFrameTree")["frameTree"]["frame"]["id"]
        result=self.call("Page.navigate",{"url":self.task["url"]})
        require(not result.get("errorText") and result["frameId"]==self.frame and self.fulfilled)
        for _ in range(100):
            frame=self.call("Page.getFrameTree")["frameTree"]["frame"]
            if frame["url"]=="about:blank":
                time.sleep(.04)
                continue
            require(frame["id"]==self.frame and frame["url"]==self.task["url"])
            ctx=self.call("Page.createIsolatedWorld",{"frameId":self.frame,"worldName":"pa-read-v1"})
            data=self.call("Runtime.evaluate",{"expression":READ,"returnByValue":True,"timeout":1500,
                           "contextId":ctx["executionContextId"]})["result"].get("value")
            require(type(data) is dict and data["location"]==self.task["url"])
            if data["done"] and data["text"].strip() and (not self.task["dynamic"] or data["ready"]):
                pages=self.pages()
                require(not self.pending and len(pages)==1 and pages[0]["targetId"]==self.target
                        and pages[0]["url"]==self.task["url"])
                result={"text":data["text"],"truncated":data["truncated"],"blocked":self.blocked,"pages":1}
                self.send("Browser.close",root=True)
                return result
            time.sleep(.04)
        raise TimeoutError()


def main():
    try:
        raw=sys.stdin.buffer.read(LIMIT+1)
        require(0<len(raw)<=LIMIT)
        task=read_request(raw)
        with launch() as pair:
            result=Page(pair,task).read()
        print(json.dumps(result,ensure_ascii=False,separators=(",",":")),flush=True)
        return 0
    except Exception as exc:
        # Only the program location is diagnostic. Never emit URLs or DOM text.
        trace=exc.__traceback__
        while trace.tb_next and trace.tb_next.tb_frame.f_code.co_name!="require":
            trace=trace.tb_next
        print(json.dumps({"failure":"read","step":trace.tb_lineno}),flush=True)
        return 1


if __name__=="__main__":
    sys.exit(main())
