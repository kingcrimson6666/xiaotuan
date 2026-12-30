"""Dispatch device-signed requests to the profile, sandbox, and credential service."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import re

from .contracts import SecurityError
from .native_control import check,public_result
from .peer_rpc import call


def refuse(message):
    return 403, {"detail":message}


OFFICIAL = re.compile(r"official/[a-zA-Z0-9][a-zA-Z0-9_-]{0,100}/[a-zA-Z0-9][a-zA-Z0-9_.-]{0,100}")
SKILL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,100}")


def skill_action(verb, path, query, body):
    # Hermes passes hub identifiers to its CLI. Only already-shipped,
    # local bundles can be installed in the network-isolated profile.
    if path in ("skills/hub/preview", "skills/hub/scan", "skills/hub/install"):
        params = query if verb == "GET" else body or {}
        value = params.get("identifier")
        return isinstance(value, str) and bool(OFFICIAL.fullmatch(value))
    if path == "skills/hub/uninstall":
        name = (body or {}).get("name")
        return isinstance(name, str) and name!="hermes-agent" and bool(SKILL.fullmatch(name))
    return verb=="GET"


def scrub_config(data):
    visible=deepcopy(data)
    # These fields are not configuration inputs for the desktop. In particular,
    # the private model bridge is never advertised as a provider.
    for name in ("providers","custom_providers","mcp_servers","credential_pool","api_key",
                 "base_url","environment","env","gateway_token","fallback_providers"):
        visible.pop(name,None)
    return public_result(visible)


def local_delivery(body):
    if not body:
        return True
    fields=body.get("updates",body)
    if not isinstance(fields,dict):
        return False
    # The native scheduler can also run scripts outside the model loop. A chat
    # or scheduled text request cannot silently grant that capability.
    if any(fields.get(key) for key in ("no_agent","script","command","workdir","cwd","shell","backend",
        "monitor_script","monitor_url","monitor","tools","toolsets","enabled_toolsets","model","provider",
        "base_url","context_from","webhook","on_failure","origin","notify","delivery_target")):
        return False
    return (fields.get("deliver") in (None,"","local") and fields.get("delivery") in (None,"","local")
            and fields.get("target") in (None,"","local") and fields.get("deliver_to") in (None,"","local"))


class NativeWorkspace:
    def __init__(self, config):
        self.sockets=config.get("operations",{})

    async def project(self,lease,proof):
        socket=self.sockets.get("workspace")
        check(socket and await asyncio.to_thread(lease.allowed))
        envelope={"account":lease.account,"device":lease.device,"proof":proof}
        try:
            reply=await asyncio.to_thread(call,socket,envelope,limit=3300000,timeout=6)
            check(reply==[200,{"ready":True}])
        except (SecurityError,OSError,ValueError):
            check(False)

    async def __call__(self,verb,path,query,body,lease,original,*,proof):
        async def worker(group):
            socket=self.sockets.get(group)
            if not socket:
                return 503,{"detail":"该云端服务尚未连接"}
            if not await asyncio.to_thread(lease.allowed):
                return refuse("设备授权已变化")
            envelope={"account":lease.account,"device":lease.device,"proof":proof}
            try:
                result=await asyncio.to_thread(call,socket,envelope,limit=3300000,timeout=24)
                if isinstance(result,list) and len(result)==2 and type(result[0]) is int:
                    return tuple(result)
            except (SecurityError,OSError,ValueError):
                pass
            return 503,{"detail":"安全区暂时未返回结果，请刷新后核对"}

        if path=="profiles/default" and verb=="GET":
            # Hermes serves the roster and a separate active-profile route.
            # A profile-by-name route only exists for edits and removal.
            status,roster=await original("GET","profiles",{"profile":"default"},None)
            if status!=200:
                return status,roster
            rows=roster.get("profiles") if isinstance(roster,dict) else None
            if not isinstance(rows,list):
                return 502,{"detail":"云端用户配置列表格式无效。"}
            for row in rows:
                if isinstance(row,dict) and row.get("name")=="default":
                    return 200,{k:row[k] for k in ("name","is_default","skill_count","gateway_running",
                                                   "description","description_auto","display_name","bot_title") if k in row}
            return 404,{"detail":"未找到默认用户配置。"}
        if path.startswith(("fs/","files/","git/","terminal/","mcp/","native/requests","plugins/kanban/")):
            if path=="mcp/catalog" and verb=="GET":
                code,personal=await worker("workspace")
                if code!=200:
                    return code,personal
                status,stock=await original()
                if status==200:
                    personal["entries"].extend(stock.get("entries",[]))
                return 200,personal
            return await worker("workspace")
        if path.startswith("providers/oauth"):
            if verb=="GET" and path=="providers/oauth":
                return await original()
            return refuse("云端使用独立凭据服务，请通过 API 密钥或自定义端点连接。")
        if path in ("env","model/options","model/info","model/auxiliary","model/set","model/recommended-default","providers/validate") or path.startswith("providers/custom-endpoints"):
            if path=="env" and verb=="GET":
                status,listing=await original()
                if status!=200:
                    return status,listing
                status,protected=await worker("models")
                if status!=200:
                    return status,protected
                for name,entry in listing.items():
                    if isinstance(entry,dict):
                        entry["redacted_value"]=None
                        if name in protected:
                            entry.update(protected[name])
                            # The runtime may group distinct data centers under
                            # one upstream key. The vault assigns each its own.
                            entry.update(category="provider",is_password=True,provider_primary=True,
                                         provider_profiles=[],advanced=False)
                        elif entry.get("provider") or entry.get("is_password"):
                            entry.update(is_set=False,managed=False)
                for name,meta in protected.items():
                    if name not in listing:
                        listing[name]=dict(**meta,description=meta["provider_label"]+" API Key",category="provider",
                                           provider_primary=True,provider_profiles=[],is_password=True,tools=[],
                                           advanced=False,custom=False,channel_managed=False,url=None)
                return 200,listing
            if path=="model/auxiliary":
                status,info=await original()
                if status!=200:
                    return status,info
                code,current=await worker("models")
                if code!=200:
                    return code,current
                return 200,{**info,"main":current}
            return await worker("models")
        if path=="config":
            if verb=="GET":
                status,cfg=await original()
                if status!=200:
                    return status,cfg
                cfg=scrub_config(cfg)
                if "models" in self.sockets:
                    code,model=await worker("models")
                    if code!=200:
                        return code,model
                    cfg["model"]=model
                if "workspace" in self.sockets:
                    code,servers=await worker("workspace")
                    if code==200:
                        cfg["mcp_servers"]=servers
                if "settings" in self.sockets:
                    code,settings=await worker("settings")
                    if code!=200:
                        return code,settings
                    for key,fields in settings.items():
                        if isinstance(fields,dict) and isinstance(cfg.get(key),dict):
                            cfg[key].update(fields)
                        else:
                            cfg[key]=fields
                return 200,cfg
            return await worker("settings")
        if path in ("skills","tools/toolsets") and verb=="GET":
            status,rows=await original()
            if status!=200:
                return status,rows
            code,options=await worker("settings")
            if code!=200:
                return status,rows
            for row in rows:
                if path=="skills":
                    row["enabled"]=row["name"] not in options
                else:
                    editable=row["name"] in options["available"]
                    row["owner_configurable"]=editable
                    if editable:
                        row.update(available=True,configured=True,enabled=options["groups"].get(row["name"],row["enabled"]))
            return status,rows
        if path=="skills/toggle" or (path.startswith("tools/toolsets/") and verb=="PUT"):
            return await worker("settings")
        if path.startswith("cron/"):
            if path=="cron/delivery-targets":
                status,targets=await original()
                if status==200:
                    targets["targets"]=[v for v in targets.get("targets",[]) if v.get("id")=="local"]
                return status,targets
            if verb!="GET" and (not local_delivery(body) or path=="cron/blueprints/instantiate"):
                return refuse("请选择仅保存到小团的定时任务。脚本和对外投递需要单独授权。")
            return await original()
        if path.startswith("skills/hub/"):
            if not skill_action(verb,path,query,body):
                return refuse("这台云电脑可以安装随 Hermes 发布的官方技能。外部技能源需要独立的下载授权。")
            return await original()
        if path.startswith(("webhooks","messaging/","pairing")) and verb!="GET":
            if not self.sockets.get("channels") or self.sockets["channels"]==self.sockets.get("settings"):
                return refuse("尚未绑定这个外部消息渠道。请先在对应平台完成授权。")
            return await worker("channels")
        if path=="logs":
            return refuse("系统日志受保护，请在审批与活动中查看操作记录。")
        if verb=="GET":
            return await original()
        if (path in ("skills","skills/content","skills/lock","profiles/default/soul",
                        "profiles/default/description","learning/node","curator/paused",
                        "ops/prompt-size","ops/doctor","ops/security-audit")
                or path.startswith("sessions/")):
            return await original()
        return refuse("此设置由云端安全区管理，未执行改动。")
