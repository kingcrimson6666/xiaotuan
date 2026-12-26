"""Safe Hermes plugin extension, loaded only on a single-owner cloud computer.

Trusted code handles only registered, typed operations. The model can never
approve proposals or turn on a disabled group. No user code runs in this process.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import stat
import threading

from security.native_settings import FLAGS_FILE, group_enabled
from security.peer_rpc import call
from security.tool_protocol import definition, NATIVE_TOOLS, strict_loads, validate

REQUESTS="/run/xt-owner-bridge/service/agent.sock"


def _await(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run,coro).result(timeout=20)


def _safe_text(value, limit):
    from security.native_control import public_result
    text=json.dumps(public_result(value),ensure_ascii=False,separators=(",",":"))
    if len(text)<=limit:
        return text
    return json.dumps({"truncated":True,"preview":text[:limit-100]},ensure_ascii=False)


def _read_memory(home):
    result={}
    base=home/"memories"
    if not base.is_dir() or base.is_symlink():
        return result
    for name in ("MEMORY.md","USER.md"):
        path=base/name
        if not path.is_file() or path.is_symlink():
            continue
        with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
            info=os.fstat(f.fileno())
            if stat.S_ISREG(info.st_mode) and info.st_nlink==1:
                result[name]=f.read(8500).decode("utf-8","replace")
    return result


def _in_profile(action, values):
    # Only enter from a matching single-use approval. No passed profile, path,
    # executable, model, delivery target, credentials or arbitrary toolsets.
    if action=="history":
        from fastapi import HTTPException
        from hermes_cli.web_routers.sessions import search_sessions
        try:
            rows=_await(search_sessions(q=values["query"],profile="default",limit=6))
        except HTTPException as e:
            if e.status_code==503 and str(e.detail).startswith("Session store is not initialized"):
                return {"matches":[],"status":"尚未初始化会话历史"}
            raise
        return {"matches":[{k:r[k] for k in ("title","snippet","role","preview","session_started","last_active")
                           if k in r} for r in rows["results"][:6]]}
    if action=="memory_list":
        from hermes_constants import get_hermes_home
        return {"memories":_read_memory(get_hermes_home())}
    from hermes_cli.web_routers import cron
    summary=("id","name","enabled","schedule","next_run_at","state")
    if action=="cron_list":
        jobs=_await(cron.list_cron_jobs("default"))
        return {"jobs":[{k:v[k] for k in summary if k in v} for v in jobs[:50]]}
    if action=="cron_create":
        if set(values)!={"name","schedule","prompt"} or not all(isinstance(v,str) and v.strip() for v in values.values()):
            raise ValueError()
        from hermes_cli.web_models import CronJobCreate
        spec=CronJobCreate(name=values["name"],schedule=values["schedule"],prompt=values["prompt"],deliver="local",
                           enabled_toolsets=[],no_agent=False)
        created=_await(cron.create_cron_job(spec,"default"))
        return {"created":{k:created[k] for k in summary if k in created}}
    raise ValueError()


def _skills(name):
    from tools.skills_tool import find_all_skills, skill_view
    installed=find_all_skills(skip_disabled=False)
    skills={s["name"]:s for s in installed if s.get("name")}
    if name=="*":
        return {"skills":[{"name":k,"description":str(v.get("description",""))[:140]} for k,v in skills.items()][:140]}
    if name not in skills:
        return {"error":"没有这个已启用的技能。"}
    view=json.loads(skill_view(name,preprocess=False))
    # Never follow linked assets, template parameters or executable directives.
    return {k:view[k] for k in ("name","content","description","success","error") if k in view}


class NativePlugin:
    def __init__(self,socket=REQUESTS,settings=FLAGS_FILE):
        self.socket=socket
        self.settings=settings
        self.lists=OrderedDict()
        self.lock=threading.Lock()

    def todos(self,session,args):
        from tools.todo_tool import TodoStore, todo_tool
        action=args["action"]
        items=strict_loads(args["items"])
        if type(items) is not list or len(items)>50 or (action=="read" and items):
            raise ValueError()
        if any(type(item) is not dict or set(item)!={"id","content","status"}
               or any(not isinstance(v,str) or not v.strip() for v in item.values())
               or item["status"] not in ("pending","in_progress","completed") for item in items):
            raise ValueError()
        with self.lock:
            if session not in self.lists:
                self.lists[session]=TodoStore()
            self.lists.move_to_end(session)
            if len(self.lists)>80:
                self.lists.popitem(last=False)
            return strict_loads(todo_tool(None if action=="read" else items,merge=action=="merge",store=self.lists[session]))

    def invoke(self,name,args,session):
        if not isinstance(session,str) or not re.fullmatch(r"[\w.:/-]{1,190}",session,re.ASCII):
            raise ValueError()
        validate(name,args,NATIVE_TOOLS)
        if name in ("pa_skills","pa_todo"):
            group="skills" if name=="pa_skills" else "todo"
            if not group_enabled(group,self.settings):
                return {"error":"已在工具设置中停用。"}
            if name=="pa_todo":
                return self.todos(session,args)
            return _skills(args["name"])
        action=args["action"]
        params=strict_loads(args["params"])
        if type(params) is not dict:
            raise ValueError()
        reply=call(self.socket,{"session":session,"action":action,"params":params},limit=65536,timeout=107)
        if name=="pa_organize" and reply=={"approved":True,"scope":action}:
            return _in_profile(action,params)
        return reply

    def handler(self,name):
        def run(args,*,session_id=None,**context):
            try:
                return _safe_text(self.invoke(name,args,session_id),16000)
            except Exception:
                return '{"error":"无法核实此操作的结果，请检查参数和授权。不要自动重试。"}'
        return run


def register_native(register_tool):
    plugin=NativePlugin()
    for name in NATIVE_TOOLS:
        register_tool(name=name,toolset="pa_safe",schema=definition(name),handler=plugin.handler(name))
