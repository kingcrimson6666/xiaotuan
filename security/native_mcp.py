"""MCP management for offline workspace servers. No credentials in the agent."""
from __future__ import annotations

import json
from pathlib import Path
import re
from .native_executor import mcp_exchange
from .native_settings import replace_json

LOCAL="xiaotuan-workspace"
NAME=re.compile(r"[a-zA-Z0-9_][A-Za-z0-9_.-]{0,83}")
BUILTIN={"command":LOCAL,"args":[],"enabled":True}
PROGRAMS={"python":"/usr/bin/python3","python3":"/usr/bin/python3","/usr/bin/python3":"/usr/bin/python3",
          "sh":"/usr/bin/sh","/usr/bin/sh":"/usr/bin/sh","bash":"/usr/bin/bash","/usr/bin/bash":"/usr/bin/bash",
          "node":"/usr/bin/node","/usr/bin/node":"/usr/bin/node"}


def filter_policy(value):
    # Older owners stored an explicit enabled-tools list, including [].
    if isinstance(value,list):
        value={"include":value}
    if not isinstance(value,dict) or set(value)-{"include","exclude"}:
        raise ValueError()
    for names in value.values():
        if (type(names) is not list or len(names)>256 or
            not all(isinstance(name,str) and NAME.fullmatch(name) for name in names)):
            raise ValueError()
    return value


def tool_allowed(item,name):
    policy=filter_policy(item.get("tools",{}))
    if "include" in policy:
        return name in policy["include"]
    return name not in policy.get("exclude",[])


def normalize(name,item):
    if not isinstance(name,str) or not NAME.fullmatch(name) or not isinstance(item,dict):
        raise ValueError()
    if item.get("url") or item.get("env") or item.get("headers") or item.get("bearer_token"):
        raise ValueError()
    if item.get("transport","stdio")!="stdio" or type(item.get("enabled",True)) is not bool:
        raise ValueError()
    policy={"tools":filter_policy(item["tools"])} if "tools" in item else {}
    if name in ("constructor","prototype","__proto__") or (item.get("name") and item["name"]!=name):
        raise ValueError()
    command=item.get("command")
    args=item.get("args") or []
    if name==LOCAL and command==LOCAL and args==[]:
        return {**BUILTIN,"enabled":item.get("enabled",True),**policy}
    if (name==LOCAL or command not in PROGRAMS or not isinstance(args,list) or not args or len(args)>24
        or not all(type(arg) is str and len(arg)<=500 and "\x00" not in arg for arg in args)):
        raise ValueError()
    if not Path(PROGRAMS[command]).is_file():
        raise ValueError()
    if any(re.search(r"(?:authorization|password|secret|access[_-]?key|api[_-]?key|token|sk-[\w-]{9,})",arg,re.I) for arg in args):
        raise ValueError()
    return {"command":command,"args":args,"enabled":item.get("enabled",True),**policy}


def catalog(data):
    return dict(entries=[dict(name=LOCAL,description="列出文档并统计字数，在隔离工作区离线运行。",
             source="xiaotuan",transport="stdio",auth_type="none",required_env=[],command=LOCAL,args=[],
             url=None,install_url=None,install_ref=None,bootstrap=[],default_enabled=None,
             post_install="点测试连接读取工具列表。",needs_install=LOCAL not in data,
             installed=LOCAL in data,enabled=data.get(LOCAL,{}).get("enabled",False))],diagnostics=[])


class McpDirectory:
    def __init__(self,state,root):
        self.path=state/"servers.json"
        self.root=root

    def rows(self):
        rows=json.loads(self.path.read_bytes()) if self.path.exists() else {}
        for item in rows.values():
            if "tools" in item:
                item["tools"]=filter_policy(item["tools"])
        return rows

    def __call__(self,verb,path,body):
        servers=self.rows()
        if path=="mcp/catalog":
            return [200,catalog(servers)]
        if path=="config":
            return [200,servers]
        if path=="mcp/servers" and verb=="GET":
            return [200,{"servers":[dict(row,name=k,transport="stdio",url=None,tools=row.get("tools"))
                    for k,row in servers.items()]}]
        parts=path.split("/")
        try:
            if path=="mcp/catalog/install" and verb=="POST":
                if body.get("name")!=LOCAL or body.get("env"):
                    return [403,{"detail":"此连接需要独立外部授权。可先添加隔离工作区中的 stdio 服务。"}]
                servers.setdefault(LOCAL,BUILTIN.copy())
            elif path=="mcp/servers" and verb=="PUT":
                new=body["servers"]
                if not isinstance(new,dict) or len(new)>24:
                    raise ValueError()
                servers={k:normalize(k,cfg) for k,cfg in new.items()}
            elif path=="mcp/servers" and verb=="POST":
                if len(servers)>=24:
                    raise ValueError()
                if body["name"] in servers:
                    return [409,{"detail":"已有同名服务。"}]
                servers[body["name"]]=normalize(body["name"],body)
            elif len(parts)>=3 and parts[1]=="servers":
                name=parts[2]
                item=servers.get(name)
                if not item:
                    return [404,{"detail":"未找到 MCP 服务。"}]
                if verb=="DELETE" and len(parts)==3:
                    servers.pop(name)
                elif verb=="PUT" and parts[3:]==["enabled"] and type(body.get("enabled")) is bool:
                    item["enabled"]=body["enabled"]
                elif verb=="PUT" and parts[3:]==["tools"]:
                    names=body.get("tools",body.get("enabled"))
                    item["tools"]=filter_policy(names)
                elif verb=="POST" and parts[3:] in (["test"],["call"]):
                    if not item["enabled"]:
                        return [409,{"detail":"请先启用该服务。"}]
                    if item["command"]==LOCAL:
                        code=Path(__file__).with_name("native_document_mcp.py").read_text("utf8")
                        command=["/usr/bin/python3","-I","-S","-B","-c",code]
                    else:
                        command=[PROGRAMS[item["command"]],*item["args"]]
                    if parts[3]=="test":
                        response=mcp_exchange(self.root,command,"tools/list",{})
                        tools=[dict(name=t["name"],enabled=tool_allowed(item,t["name"]),description=str(t.get("description",""))[:600],
                                 inputSchema=t.get("inputSchema",{})) for t in response["tools"][:128]
                                 if NAME.fullmatch(t["name"])]
                        return [200,dict(ok=True,tools=tools)]
                    tool=body["name"]
                    if not NAME.fullmatch(tool) or type(body.get("arguments")) is not dict or not tool_allowed(item,tool):
                        return [403,{"detail":"这个工具没有获得执行权限。"}]
                    response=mcp_exchange(self.root,command,"tools/call",{"name":tool,"arguments":body["arguments"]})
                    return [200,dict(ok=not response.get("isError"),content=[
                        {"type":"text","text":str(x["text"])[:32000]} for x in response.get("content",[])[:12]
                        if x.get("type")=="text"])]
                else:
                    raise ValueError()
            else:
                raise ValueError()
            replace_json(self.path,servers)
            return [200,dict(ok=True,success=True,name=body.get("name"),installed=True)]
        except (KeyError,ValueError,TypeError,IndexError,AttributeError,OSError):
            if parts[-1]=="test":
                return [200,{"ok":False,"tools":[],"error":"无法连接，请检查工作区里的脚本和启动参数。"}]
            return [422,{"detail":"只支持隔离工作区中的 stdio 服务。请检查命令、脚本和工具参数，勿在参数中填写凭据。"}]
