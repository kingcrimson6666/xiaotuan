"""One-shot local decisions for a single cloud computer.

The runtime socket only accepts a proposal. The distinct, device-signed
owner socket holds the authority to execute it. No restart resumes work.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import secrets
import threading
import time
import unicodedata

from .native_control import encode, public_result, check, SECRET_TEXT
from .native_mcp import NAME
from .native_settings import group_enabled

MAX_PENDING = 6
# Never accept URLs, argv, cwd overrides, tool definitions or RPC names here.
# A command is run only by the workspace sandbox after specific confirmation.
ACTIONS = {
    "list": ("file", "查看云端目录", "GET", "fs/list", {"path"}),
    "read": ("file", "读取云端文件", "GET", "fs/read-text", {"path"}),
    "create": ("file", "新建云端文件", "POST", "fs/write-text", {"path", "content"}),
    "edit": ("file", "更新云端文件", "POST", "fs/write-text", {"path", "content", "stamp"}),
    "mkdir": ("file", "新建云端目录", "POST", "files/mkdir", {"path"}),
    "terminal": ("terminal", "执行云端命令", "POST", "terminal/run", {"path", "command"}),
    "python": ("code_execution", "运行 Python", "POST", "terminal/python", {"path", "code"}),
    "git_status": ("git", "读取 Git 状态", "GET", "git/status", {"path"}),
    "git_diff": ("git", "读取文件变更", "GET", "git/file-diff", {"path", "file"}),
    "mcp_tools": ("mcp", "启动 MCP 并读取工具", "POST", "mcp", {"server"}),
    "mcp_call": ("mcp", "调用 MCP 工具", "POST", "mcp", {"server", "name", "arguments"}),
    # These three commands only grant the exact, in-profile runtime operation.
    "history": ("session_search", "检索历史会话", None, None, {"query"}),
    "cron_list": ("cronjob", "查看定时任务", None, None, set()),
    "cron_create": ("cronjob", "创建仅保存在小团的定时任务", None, None, {"name","schedule","prompt"}),
    "memory_list": ("memory", "查看 Hermes 记忆", None, None, set()),
}
EXPLANATION = "结果将交给本次对话中的模型。"

@dataclass
class Proposal:
    key: str
    session: str
    action: str
    values: dict
    preview: str
    digest: str
    expires: float
    waiting: threading.Event = field(default_factory=threading.Event)
    accepted: bool = False
    result: dict | None = None

    def public(self, now):
        return {"id":self.key,"action":self.action,"title":ACTIONS[self.action][1],
                "preview":self.preview,"digest":self.digest,"remaining":max(0,int(self.expires-now))}

def _snapshot(workspace, action, params):
    group, title, _, _, keys = ACTIONS[action]
    check(type(params) is dict and set(params)==keys)
    check(all(type(value) is str for key,value in params.items() if key!="arguments"))
    info=dict(params)
    if "path" in params:
        path=params["path"]
        check(path=="/workspace" or path.startswith("/workspace/"))
        check(all(part not in ("", ".", "..") for part in path.split("/")[1:]))
        check("\\" not in path and len(path)<=260)
    if action=="edit":
        check(re.fullmatch("[a-f0-9]{64}",params["stamp"]))
    if group=="mcp":
        name=params["server"]
        check(NAME.fullmatch(name))
        if action=="mcp_call":
            check(type(params["arguments"]) is dict and NAME.fullmatch(params["name"]))
        server=workspace.mcp.rows().get(name)
        check(server and server["enabled"])
        info["launch"]={k:server[k] for k in ("command","args")}
        info["policy"]=server.get("tools")
    if action=="history":
        check(1<=len(params["query"].strip())<=128)
    preview=json.dumps(info,ensure_ascii=False,sort_keys=True,indent=2)
    check(len(preview)<=880 and not SECRET_TEXT.search(preview))
    check(not any(unicodedata.category(c)=="Cf" or c in "\u2028\u2029" for c in preview))
    check(public_result(info)==info)
    return title+"\n"+preview+"\n"+EXPLANATION

def _bounded(result):
    visible=public_result(result)
    if len(encode(visible))<=24576:
        return visible
    if type(visible) is dict:
        for key in ("text","output","diff","entries","content","files"):
            if key in visible and isinstance(visible[key],(list,str)):
                visible["truncated"]=True
                value=visible[key]
                while value and len(encode(visible))>24576:
                    value=value[:len(value)//2]
                    visible[key]=value
                if len(encode(visible))<=24576:
                    return visible
    return {"error":"内容过多，请在云端工作区查看，无法返回完整结果。"}

class AgentRequests:
    def __init__(self, workspace, settings="/run/xt-owner-settings-view/options.json", *, ttl=80, clock=time.monotonic):
        self.workspace=workspace
        self.settings=Path(settings)
        self.clock=clock
        self.ttl=ttl
        self.lock=threading.Lock()
        self.queued={}
        self.history=deque(maxlen=40)

    def enabled(self,action):
        return group_enabled(ACTIONS[action][0],self.settings)

    def record(self, task, state):
        entry={"title":ACTIONS[task.action][1],"status":state,
               "time":int(time.time()),"reference":task.key[:10]}
        self.history.appendleft(entry)
        # No paths, arguments, outputs or conversation identifiers are logged.
        print("native_decision",task.action,state,entry["reference"],flush=True)

    def expire(self):
        for key,item in list(self.queued.items()):
            if self.clock()>=item.expires:
                self.queued.pop(key)
                self.record(item,"expired")
                item.waiting.set()

    def propose(self, request):
        try:
            check(set(request)=={"session","action","params"})
            action=request["action"]
            session=request["session"]
            check(type(session) is str and re.fullmatch(r"[\w.:/-]{1,190}",session,re.ASCII))
            if action=="mcp_list" and request["params"]=={}:
                check(group_enabled("mcp",self.settings))
                return {"servers":[k for k,v in self.workspace.mcp.rows().items() if v["enabled"]][:50]}
            check(action in ACTIONS and self.enabled(action))
            # Freeze all arguments before displaying the proposal, including nested MCP fields.
            raw=encode(request["params"])
            check(len(raw)<6000)
            values=json.loads(raw)
            preview=_snapshot(self.workspace,action,values)
            key=secrets.token_hex(16)
            digest=hashlib.sha256(encode([key,session,action,values,preview])).hexdigest()
            with self.lock:
                self.expire()
                if len(self.queued)>=MAX_PENDING or any(p.session==session for p in self.queued.values()):
                    return {"error":"有待处理的授权，本次操作未执行。"}
                task=Proposal(key,session,action,values,preview,digest,self.clock()+self.ttl)
                self.queued[key]=task
            task.waiting.wait(self.ttl)
            with self.lock:
                if self.queued.pop(key,None) is not None:
                    self.record(task,"expired")
                approved=task.accepted
            if approved:
                # The decision thread owns the one execution, never the waiter.
                task.waiting.wait(21)
            return task.result or {"error":"未获授权、已超时或结果未核验。请勿自动重试。"}
        except (TypeError,KeyError,ValueError,OSError,RecursionError):
            return {"error":"请检查参数和工具开关。敏感信息或过长的操作请在云端工作区手动处理。"}

    def control(self,verb,path,body):
        with self.lock:
            self.expire()
            if verb=="GET" and path=="native/requests":
                return [200,{"pending":[item.public(self.clock()) for item in self.queued.values()],
                             "history":list(self.history)}]
            bits=path.split("/")
            if verb!="POST" or len(bits)!=4 or bits[:2]!=["native","requests"] or bits[3] not in ("approve","reject"):
                return [403,{"detail":"不支持的授权操作。"}]
            task=self.queued.get(bits[2])
            if task is None:
                return [409,{"detail":"操作已过期或已处理。"}]
            if body!={"preview":task.preview,"digest":task.digest}:
                return [409,{"detail":"审批内容已变化，未执行。"}]
            self.queued.pop(task.key)
            if bits[3]=="reject":
                task.result={"error":"用户拒绝了本次操作。"}
                self.record(task,"rejected")
                task.waiting.set()
                return [200,{"ok":True,"status":"rejected"}]
            task.accepted=True
        state="failed"
        try:
            group,title,method,route,_=ACTIONS[task.action]
            params=dict(task.values)
            with self.workspace.lock:
                check(self.clock()<task.expires and self.enabled(task.action))
                check(_snapshot(self.workspace,task.action,params)==task.preview)
                if method is None:
                    task.result={"approved":True,"scope":task.action}
                    state="approved"
                else:
                    if task.action=="create":
                        params["create"]=True
                    if group=="mcp":
                        server=params.pop("server")
                        route="mcp/servers/"+server+("/test" if task.action=="mcp_tools" else "/call")
                    code,value=self.workspace(method,route,params if method=="GET" else {},params if method=="POST" else None)
                    if 200<=code<300:
                        task.result={"result":_bounded(value)}
                        state="failed" if isinstance(value,dict) and value.get("ok") is False else "completed"
                    else:
                        task.result={"error":"工作区拒绝或未完成操作，请核对文件与服务状态。"}
        except Exception:
            task.result={"error":"执行条件发生变化或结果无法核验，不要自动重试。"}
        finally:
            with self.lock:
                self.record(task,state)
                task.waiting.set()
        return [200,{"ok":state!="failed","status":state}]
