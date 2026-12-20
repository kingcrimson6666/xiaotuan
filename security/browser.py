"""One disposable Chromium per action, for a private, single-account service."""
import base64
from contextlib import closing, contextmanager
from hashlib import sha256
import hmac
import re
from http.server import BaseHTTPRequestHandler,HTTPServer
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs

from .browser_contract import FORM_HTML,FORM_PAGE,FORM_VERSION,ORIGIN,POST_TARGET,TRIAL_DOC,TRIAL_URL
from .contracts import SecurityError, identifier
from .deliveries import FORM,check_ticket
from .ipc import encode
from .peer_rpc import call
from .sources import MAX_RESPONSE,source_digest,resolve_source
from .tool_jobs import require
from .tool_protocol import strict_loads

RPC_LIMIT=1024*1024
ROOT=Path(__file__).resolve().parents[1]
DRIVER=ROOT/"security/browser_worker.cjs"


class Browser:
    def __init__(self, account, node, playwright, binary):
        self.account=identifier(account)
        self.runtime=(Path(node),Path(playwright),Path(binary))
        if not all(p.is_absolute() and p.exists() for p in self.runtime):
            raise ValueError("missing local browser runtime")
        self.lock=threading.Lock()

    def _run(self, task):
        if not self.lock.acquire(timeout=2):
            raise SecurityError(429,"浏览器正在处理上一项任务")
        try:
            with tempfile.TemporaryDirectory(prefix="pa-browser-") as d:
                node,pw,chrome=self.runtime
                env={k:os.environ[k] for k in ("LD_LIBRARY_PATH","FONTCONFIG_FILE","SYSTEMROOT",
                                              "WINDIR","SystemDrive","COMSPEC") if k in os.environ}
                env.update(HOME=d,TMPDIR=d,TEMP=d,TMP=d,USERPROFILE=d,PATH=str(node.parent),
                           PA_PLAYWRIGHT=str(pw),PA_CHROMIUM=str(chrome),PA_PROFILE=str(Path(d)/"profile"))
                command=[str(node),str(DRIVER)]
                if sys.platform=="linux":
                    command=[sys.executable,"-I","-S","-B",str(DRIVER.with_name("browser_guard.py")),str(node)]
                    if task["kind"]=="read":
                        command.append("--read")
                proc=subprocess.Popen(command,env=env,cwd=d,stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,stdin=subprocess.PIPE,close_fds=True,start_new_session=True,
                    creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
                try:
                    data,_=proc.communicate(encode(task),timeout=38)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.communicate(timeout=6)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.communicate(timeout=3)
                    raise SecurityError(503,"浏览器超时，未确认操作结果") from None
                if proc.returncode and len(data)<100 and re.fullmatch(rb'\{"failure": "read", "step": [0-9]{1,4}\}\s*',data):
                    print("reader stopped at",strict_loads(data)["step"],file=sys.stderr,flush=True)
                if proc.returncode or len(data)>65536:
                    raise SecurityError(503,"隔离浏览器不可用")
                result=strict_loads(data)
                require(type(result) is dict and result.get("pages")==1,503,"浏览器结果不完整")
                return result
        finally:
            self.lock.release()

    def read(self, source, blob):
        require(source.mode=="browser" and 0<len(blob)<=MAX_RESPONSE)
        if source.url==TRIAL_URL:
            require(blob==TRIAL_DOC,409,"演练页面版本不符")
        result=self._run({"kind":"read","url":source.url,"html":blob.decode("utf-8-sig"),
                          "dynamic":source.url==TRIAL_URL})
        text=result["text"]
        require(type(text) is str and 0<len(text)<=5500 and "\0" not in text,409,"网页内容为空或过长")
        if source.url==TRIAL_URL:
            require("14:30" in text and "松林厅" in text and result["blocked"]>0,409,"页面验证失败")
        return text,result["truncated"] is True

    def fill(self, values, *, proof=None, deadline=None):
        result=self._run({"kind":"submit" if proof else "preview","html":FORM_HTML,"url":FORM_PAGE,
                    "subject":values["subject"],"body":values["body"],"proof":proof,"deadline":deadline})
        require(result.get("filled") and result["submitted"]==bool(proof),503,"表单操作结果未核实")
        return result


def read_adapter(sources, browser, req):
    require(set(req) in ({"source","digest","document"},{"source","digest","document","url"}))
    entry=resolve_source(sources,req["source"],req.get("url"))
    require(entry and entry.mode=="browser" and source_digest(entry)==req["digest"],403,"此页面未登记")
    blob=base64.b64decode(req["document"],validate=True)
    text,cut=browser.read(entry,blob)
    return {"text":text,"truncated":cut,"sha":sha256(blob).hexdigest()}


class BrowserClient:
    def __init__(self,path):
        self.path=path

    def __call__(self,source,blob):
        result=call(self.path,dict(source=source.id,digest=source_digest(source),url=source.url,
                                  document=base64.b64encode(blob).decode("ascii")),limit=RPC_LIMIT,timeout=43)
        require(result["sha"]==sha256(blob).hexdigest() and type(result["text"]) is str
                and 0<len(result["text"])<=5500 and type(result["truncated"]) is bool,409,"动态资料校验失败")
        return result["text"],result["truncated"]


class Form:
    """The only live HTTP target is a loopback fixture in the browser's private network namespace."""
    def __init__(self,path,browser,clock=time.time):
        self.path=path
        self.browser=browser
        self.clock=clock
        self.lock=threading.Lock()
        with closing(sqlite3.connect(path)) as db,db:
            db.execute("""CREATE TABLE IF NOT EXISTS receipts(
              execution TEXT PRIMARY KEY, digest TEXT NOT NULL, stored TEXT NOT NULL,
              received REAL NOT NULL)""")

    def public(self,account):
        require(account==self.browser.account,403,"未登记的表单账号")
        return {"linked":True,"ref":"trial-form-v1","form_version":FORM_VERSION,
                "address":POST_TARGET,"sender":"个人助理 · 演练账号","can_send":True}

    def receipt(self,execution):
        with closing(sqlite3.connect(self.path)) as db:
            return execution if db.execute("SELECT 1 FROM receipts WHERE execution=?",(execution,)).fetchone() else None

    def _accept(self, execution,ticket,submitted):
        now=self.clock()
        expected=ticket["intent"]
        require(now<ticket["expires"] and submitted=={k:expected[k] for k in ("subject","body")},409,"表单内容已变更")
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("INSERT INTO receipts VALUES(?,?,?,?)",
                      (execution,ticket["digest"],sha256(encode(submitted)).hexdigest(),now))

    @contextmanager
    def _site(self,execution,ticket,proof):
        owner=self
        class Request(BaseHTTPRequestHandler):
            timeout=3
            def log_message(self,*_):
                pass
            def do_POST(self):
                try:
                    require(ORIGIN+self.path==POST_TARGET and self.headers.get_all("Host")==[ORIGIN[7:]])
                    require(self.headers.get_all("Content-Type")==["application/x-www-form-urlencoded"])
                    require(self.headers.get("Transfer-Encoding") is None and
                            hmac.compare_digest(self.headers.get("x-pa-check",""),proof))
                    length=int(self.headers["Content-Length"])
                    require(0<length<=18000)
                    values=parse_qs(self.rfile.read(length).decode("ascii"),strict_parsing=True,
                                    keep_blank_values=True,errors="strict",max_num_fields=2)
                    require(set(values)=={"subject","body"} and all(len(v)==1 for v in values.values()))
                    owner._accept(execution,ticket,{k:v[0].replace("\r\n","\n") for k,v in values.items()})
                except Exception:
                    self.send_error(409)
                    return
                self.send_response(200)
                self.send_header("Content-Type","text/plain; charset=utf-8")
                self.send_header("Cache-Control","no-store")
                self.send_header("Content-Length","8")
                self.end_headers()
                self.wfile.write(b"received")
        class Trial(HTTPServer):
            def handle_error(self,*args):
                pass
        with Trial(("127.0.0.1",48665),Request) as http:
            thread=threading.Thread(target=http.serve_forever,args=(0.1,),daemon=True)
            thread.start()
            try:
                yield
            finally:
                http.shutdown()
                thread.join(3)

    def submit(self,execution,ticket,blob):
        with self.lock:
            intent=check_ticket(execution,ticket,blob,self.clock(),FORM)
            p=self.public(ticket["account"])
            require((intent["credential_ref"],intent["recipient"],intent["sender_address"],intent["form_version"])
                    ==(p["ref"],p["address"],p["sender"],p["form_version"]),409,"表单地址或版本已变更")
            with closing(sqlite3.connect(self.path)) as db:
                prior=db.execute("SELECT digest FROM receipts WHERE execution=?",(execution,)).fetchone()
                if prior:
                    require(prior[0]==ticket["digest"],409,"已提交的内容不匹配")
                    return execution
            proof=secrets.token_urlsafe(32)
            with self._site(execution,ticket,proof):
                self.browser.fill(intent,proof=proof,deadline=ticket["expires"])
            return self.receipt(execution)
