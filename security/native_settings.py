"""Persist only settings supported by the cloud runtime.

This worker has no model key, no access to the profile, and no network.
It publishes a bounded configuration overlay for the read-only Hermes mount.
"""
from __future__ import annotations

from copy import deepcopy
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SAFE_WORD=re.compile(r"^[\w ./:+,~%-]{1,90}$")
SKILL_NAME=re.compile(r"^[\w.-]{1,120}$")
TOOL_GROUPS={"file","terminal","code_execution","skills","session_search","todo","cronjob","memory","mcp","git"}
FLAGS_FILE="/run/xt-owner-settings/public/options.json"


def group_enabled(name,filename=FLAGS_FILE):
    """A missing, invalid or inaccessible policy never widens tool access."""
    try:
        explicit=json.loads(Path(filename).read_bytes())["groups"]
        return (name in TOOL_GROUPS and isinstance(explicit,dict)
                and explicit.get(name,True) is True
                and (name!="git" or explicit.get("file",True) is True)
                and (name!="mcp" or explicit.get("code_execution",True) is True))
    except (OSError,ValueError,TypeError,KeyError):
        return False
RANGES={
    "agent.max_turns":(1,100),"agent.api_max_retries":(0,5),"agent.run_budget_seconds":(15,900),
    "agent.budget_warning_ratio":(0.1,1),"agent.gateway_timeout":(30,600),
    "compression.threshold":(.05,.99),"compression.target_ratio":(.05,.95),
    "compression.protect_last_n":(1,200),"compression.min_messages":(2,200),
    "memory.memory_char_limit":(200,50000),"memory.user_char_limit":(200,50000),
    "memory.nudge_interval":(1,1000),"skills.index_desc_limit":(10,1000),
    "file_read_max_chars":(256,120000),"context_file_max_chars":(256,120000),
    "curator.interval_hours":(1,720),"curator.stale_after_days":(1,720),"curator.archive_after_days":(3,3650),
}
FLAGS={"memory.memory_enabled","memory.user_profile_enabled","memory.prefetch_spill_enabled",
       "compression.enabled","curator.enabled","agent.stream","streaming.enabled","streaming.show_tool_calls",
       "prompt_caching.enabled","voice.enabled","voice.auto_tts","voice.auto_stop","voice.push_to_talk",
       "tts.streaming","stt.enabled","privacy.redact_pii","privacy.mask_pii","privacy.redact_secrets"}
WORDS={"agent.reasoning_effort","agent.text_verbosity","agent.service_tier","agent.personality",
       "streaming.mode","compression.strategy","voice.language","stt.language","tts.edge.voice"}
BLOCKED=re.compile(r"password|secret|key|header|token|env|auth|url|path|script|shell|executable|command|callback|hook|plugin|external|startup|unsafe|auto_approve|connection")

def checked_setting(name,value):
    if name=="timezone" and type(value) is str and len(value)<=64:
        try:
            ZoneInfo(value)
            return True
        except (ValueError,ZoneInfoNotFoundError):
            return False
    if name in RANGES:
        lo,hi=RANGES[name]
        return type(value) in (float,int) and math.isfinite(value) and lo<=value<=hi and (type(lo) is float or type(value) is int)
    if name in FLAGS:
        return type(value) is bool
    if name in WORDS:
        return type(value) is str and bool(SAFE_WORD.fullmatch(value))
    if re.fullmatch(r"display\.[a-z][a-z0-9_]{0,62}",name) and not BLOCKED.search(name):
        return (type(value) is bool or type(value) is int and 0<=value<=10000 or
                type(value) is str and (not value or bool(SAFE_WORD.fullmatch(value))))
    return False


def merge_values(base,addition):
    result=deepcopy(base)
    for key,value in addition.items():
        if isinstance(value,dict) and isinstance(result.get(key),dict):
            result[key]=merge_values(result[key],value)
        else:
            result[key]=deepcopy(value)
    return result


def replace_json(path,data,public=False):
    path=Path(path)
    buf=json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode("utf8")
    if len(buf)>524288:
        raise ValueError("配置过大")
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=".stage-")
    try:
        with os.fdopen(fd,"wb") as handle:
            handle.write(buf)
            handle.flush()
            os.fchmod(handle.fileno(),0o644 if public else 0o600)
            os.fsync(handle.fileno())
        os.replace(tmp,path)
        directory=os.open(path.parent,os.O_DIRECTORY|os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(tmp).unlink(missing_ok=True)


def set_nested(config,name,value):
    cursor=config
    *parents,key=name.split(".")
    for component in parents:
        cursor=cursor.setdefault(component,{})
    if value is None:
        cursor.pop(key,None)
    else:
        cursor[key]=value


def overlay(data):
    cfg={}
    for name,value in data.get("values",{}).items():
        if checked_setting(name,value):
            set_nested(cfg,name,value)
    skills=data.get("disabled",[])
    if skills:
        cfg.setdefault("skills",{})["disabled"]=[s for s in skills if SKILL_NAME.fullmatch(s) and s!="hermes-agent"]
    return cfg


def load_overlay(config,filename=FLAGS_FILE):
    """Runtime reads this on each config load. The base remains root-owned."""
    path=Path(filename)
    if not path.is_file():
        return config
    data=json.loads(path.read_bytes())
    extra=overlay(data)
    if data.get("groups",{}).get("skills") is False:
        extra.setdefault("skills",{})["enabled"]=False
    return merge_values(config,extra)


class Settings:
    def __init__(self,state):
        self.state=Path(state)
        self.path=self.state/"public/options.json"
        self.path.parent.mkdir(exist_ok=True)
        self.path.parent.chmod(0o755)
        self.lock=threading.RLock()
        if not self.path.exists():
            replace_json(self.path,{"values":{},"disabled":[],"groups":{}},True)

    def __call__(self,verb,path,query,body):
        with self.lock:
            data=json.loads(self.path.read_bytes())
            if verb=="GET":
                if path=="config":
                    return [200,overlay(data)]
                if path=="tools/toolsets":
                    return [200,dict(available=sorted(TOOL_GROUPS),
                                    groups={name:group_enabled(name,self.path) for name in TOOL_GROUPS})]
                if path=="skills":
                    return [200,data.get("disabled",[])]
                return [404,{"detail":"未找到此配置"}]
            if verb!="PUT" or not isinstance(body,dict):
                return [403,{"detail":"请在本人设备修改对应设置。"}]
            reply={"ok":True}
            if path=="config":
                changes=body.get("changes")
                if not isinstance(changes,dict) or len(changes)>90 or set(body)!={"changes"}:
                    return [409,{"detail":"请刷新配置页后重试。"}]
                for name,value in changes.items():
                    if value is None:
                        data["values"].pop(name,None)
                    elif checked_setting(name,value):
                        data["values"][name]=value
                    else:
                        return [403,{"detail":"该设置由云端管理，其他改动也未保存。"}]
            elif path=="skills/toggle":
                name=body.get("name")
                if not isinstance(name,str) or not SKILL_NAME.fullmatch(name) or name in (".","..","hermes-agent") or type(body.get("enabled")) is not bool:
                    return [403,{"detail":"无法停用受保护的基础技能。"}]
                disabled=set(data["disabled"])
                (disabled.discard if body["enabled"] else disabled.add)(name)
                data["disabled"]=sorted(disabled)
                reply.update(name=name,enabled=body["enabled"])
            elif path.startswith("tools/toolsets/") and path.split("/")[-1] in TOOL_GROUPS and type(body.get("enabled")) is bool:
                name=path.split("/")[-1]
                data["groups"][name]=body["enabled"]
                reply.update(name=name,platform="desktop",enabled=body["enabled"])
            else:
                return [403,{"detail":"该功能需要单独的云端服务或凭据，未更改权限。"}]
            replace_json(self.path,data,True)
            return [200,reply]
