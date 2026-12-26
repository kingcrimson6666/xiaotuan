"""Cloud model directory. Kept inside the credential boundary, never loaded by Hermes.

Only endpoint ids, labels and model names cross into the application. Transport
uses the existing authenticated egress socket. The immutable built-in slot still
refers to the systemd credential, and is never overwritten or sent to new hosts.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import json
import http.client
import re
import sqlite3
import threading
from urllib.parse import urlsplit

from .model_proxy import _CREDENTIAL

DEFAULT = "xiaotuan-default"
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+-]{0,127}")
IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_-]{0,59}")
MASK = "••••••••"


@dataclass(frozen=True)
class Provider:
    key: str
    label: str
    endpoint: str
    models: tuple

    @property
    def host(self):
        return urlsplit(self.endpoint).hostname


CATALOG = {
    "openai-api": Provider("OPENAI_API_KEY","OpenAI","https://api.openai.com/v1",("gpt-4.1-mini","gpt-4.1")),
    "anthropic": Provider("ANTHROPIC_API_KEY","Anthropic","https://api.anthropic.com/v1",()),
    "deepseek": Provider("DEEPSEEK_API_KEY","DeepSeek","https://api.deepseek.com",("deepseek-v4-flash","deepseek-v4-pro")),
    "alibaba": Provider("DASHSCOPE_API_KEY","阿里云百炼","https://dashscope.aliyuncs.com/compatible-mode/v1",("qwen-plus","qwen-flash","qwen-max")),
    "alibaba-intl": Provider("DASHSCOPE_INTL_API_KEY","阿里云百炼（国际）","https://dashscope-intl.aliyuncs.com/compatible-mode/v1",("qwen-plus",)),
    "zai": Provider("GLM_API_KEY","Z.ai","https://api.z.ai/api/paas/v4",()),
    "zai-cn": Provider("ZHIPUAI_API_KEY","智谱","https://open.bigmodel.cn/api/paas/v4",()),
    "gemini": Provider("GEMINI_API_KEY","Google Gemini","https://generativelanguage.googleapis.com/v1beta/openai",()),
    "xai": Provider("XAI_API_KEY","xAI","https://api.x.ai/v1",()),
    "openrouter": Provider("OPENROUTER_API_KEY","OpenRouter","https://openrouter.ai/api/v1",()),
    "moonshot": Provider("MOONSHOT_API_KEY","Moonshot","https://api.moonshot.cn/v1",("kimi-k2.5",)),
    "minimax": Provider("MINIMAX_API_KEY","MiniMax","https://api.minimax.io/v1",()),
    "minimax-cn": Provider("MINIMAX_CN_API_KEY","MiniMax（中国）","https://api.minimaxi.com/v1",()),
    "siliconflow": Provider("SILICONFLOW_API_KEY","硅基流动","https://api.siliconflow.cn/v1",()),
    "nvidia": Provider("NVIDIA_API_KEY","NVIDIA","https://integrate.api.nvidia.com/v1",()),
    "stepfun": Provider("STEPFUN_API_KEY","阶跃星辰","https://api.stepfun.com/v1",()),
    "groq": Provider("GROQ_API_KEY","Groq","https://api.groq.com/openai/v1",()),
    "mistral": Provider("MISTRAL_API_KEY","Mistral","https://api.mistral.ai/v1",()),
    "together": Provider("TOGETHER_API_KEY","Together","https://api.together.xyz/v1",()),
    "perplexity": Provider("PERPLEXITY_API_KEY","Perplexity","https://api.perplexity.ai",()),
}
BY_NAME = {p.key:k for k,p in CATALOG.items()}
HOSTS = frozenset(p.host for p in CATALOG.values())
ENDPOINTS = frozenset(p.endpoint for p in CATALOG.values()) | {"https://api.deepseek.com/v1"}


def valid_key(key):
    return type(key) is str and 6<=len(key)<=512 and bool(_CREDENTIAL.fullmatch(key))


def model_list(values):
    if not isinstance(values,list):
        return []
    return list(dict.fromkeys(x for x in values if type(x) is str and MODEL.fullmatch(x)))[:200]


def query_models(network,endpoint,secret):
    """Only a credential-scoped metadata GET. Do not follow provider redirects."""
    if endpoint not in ENDPOINTS or not valid_key(secret):
        return False,False,[],"请检查服务地址和密钥。"
    parts=urlsplit(endpoint)
    conn=None
    try:
        conn=network(parts.hostname,443)
        conn.timeout=9
        headers={"Authorization":"Bearer "+secret,"Accept":"application/json","Accept-Encoding":"identity"}
        if parts.hostname=="api.anthropic.com":
            headers={"x-api-key":secret,"anthropic-version":"2023-06-01","Accept":"application/json"}
        conn.request("GET",parts.path+"/models",headers=headers)
        resp=conn.getresponse()
        if resp.status in (401,403):
            return False,True,[],"服务商拒绝了凭据，请核对密钥和项目权限。"
        if resp.status!=200 or resp.getheader("Location"):
            return False,True,[],"服务商未提供模型列表，请检查服务地址、权限与配额。"
        data=resp.read(1048577)
        if len(data)>1048576 or secret.encode() in data:
            raise ValueError()
        obj=json.loads(data)
        rows=obj.get("data",obj.get("models",[]))
        models=model_list([x.get("id",x.get("name")) for x in rows if type(x) is dict])
        if not models:
            return False,True,[],"未取得可用模型。"
        return True,True,models,"已连接并读取模型列表，尚未请求推理。"
    except (OSError,ValueError,TypeError,AttributeError,http.client.HTTPException):
        return False,False,[],"暂时无法验证该服务商，请稍后重试。"
    finally:
        if conn is not None:
            conn.close()


def invalid(detail="请检查模型、密钥和地址。", status=422):
    return [status,{"detail":detail}]


class ModelDirectory:
    def __init__(self,path,base_model,network):
        self.path=path
        self.base_model=base_model
        self.network=network
        self.lock=threading.RLock()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("""CREATE TABLE IF NOT EXISTS credentials (
                slug TEXT PRIMARY KEY, label TEXT NOT NULL, endpoint TEXT NOT NULL,
                secret TEXT NOT NULL, models TEXT NOT NULL, preferred TEXT NOT NULL, context INTEGER)""")
            db.execute("CREATE TABLE IF NOT EXISTS choice(id INTEGER PRIMARY KEY CHECK(id=1), slug TEXT, model TEXT)")
            db.execute("INSERT OR IGNORE INTO choice VALUES(1,?,?)",(DEFAULT,base_model))

    def selected(self):
        with self.lock, closing(sqlite3.connect(self.path)) as db:
            slug,model=db.execute("SELECT slug,model FROM choice WHERE id=1").fetchone()
            if slug==DEFAULT and model==self.base_model:
                return None
            endpoint,key=db.execute("SELECT endpoint,secret FROM credentials WHERE slug=?",(slug,)).fetchone()
            if endpoint not in ENDPOINTS or not valid_key(key) or not MODEL.fullmatch(model):
                raise ValueError("模型配置不可用")
            url=urlsplit(endpoint)
            return (url.hostname,url.path+"/chat/completions",model,key)

    def __call__(self,verb,path,query,body):
        if body is None:
            body={}
        if path in ("providers/validate","providers/custom-endpoints/validate") and verb=="POST":
            return self.validate(path,body)
        with self.lock, closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA secure_delete=ON")
            data={x["slug"]:dict(x) for x in db.execute("SELECT slug,label,endpoint,models,preferred,context FROM credentials")}
            slug,model=db.execute("SELECT slug,model FROM choice WHERE id=1").fetchone()
            if path=="env":
                if verb=="GET":
                    return [200,{p.key:dict(is_set=k in data,redacted_value=MASK if k in data else None,managed=True,
                                provider=k,provider_label=p.label)
                                 for k,p in CATALOG.items()}]
                key=body.get("key")
                if key not in BY_NAME:
                    return invalid("请用已登记的模型服务商配置此凭据。")
                item=BY_NAME[key]
                if verb=="DELETE":
                    return self.remove(db,item,slug)
                secret=body.get("value")
                if verb!="PUT" or not valid_key(secret):
                    return invalid()
                entry=CATALOG[item]
                models=list(entry.models)
                self.store(db,item,entry.label,entry.endpoint,secret,models,models[0] if models else "",None)
                return [200,{"ok":True}]
            if path=="config" and verb=="GET":
                return [200,{"default":model,"provider":slug}]
            if path in ("model/info","model/auxiliary") and verb=="GET":
                result={"provider":slug,"model":model}
                if path=="model/auxiliary":
                    return [200,result]
                context=data.get(slug,{}).get("context") or 0
                result.update(config_context_length=context,auto_context_length=0,
                              effective_context_length=context,capabilities={})
                return [200,result]
            if path=="model/options" and verb=="GET":
                choices=[dict(slug=DEFAULT,name="小团默认",models=[self.base_model],total_models=1,is_current=slug==DEFAULT,
                              is_user_defined=False,authenticated=True,source="hermes",capabilities={},featured_models=[])]
                for name,row in data.items():
                    models=json.loads(row["models"])
                    if name==slug and model not in models:
                        models.insert(0,model)
                    choices.append(dict(slug=name,name=row["label"],models=models,total_models=len(models),is_current=name==slug,
                                   is_user_defined=name.startswith("custom-"),authenticated=True,source="hermes",
                                   capabilities={},featured_models=[]))
                return [200,dict(providers=choices,provider=slug,model=model)]
            if path=="model/recommended-default" and verb=="GET":
                item=query.get("provider","")
                chosen=self.base_model if item==DEFAULT else data.get(item,{}).get("preferred","")
                return [200,dict(provider=item,model=chosen,free_tier=None)]
            if path=="model/set" and verb=="POST":
                item,chosen=body.get("provider"),body.get("model")
                if body.get("scope","main")!="main":
                    return invalid("当前工作区只允许切换主模型。")
                if item in ("openai","chatgpt"):
                    item="openai-api"
                if item=="custom" and body.get("base_url"):
                    matched=[k for k,d in data.items() if d["endpoint"]==body["base_url"].rstrip("/") and k.startswith("custom-")]
                    if len(matched)!=1:
                        return invalid("请选择已保存的端点。")
                    item=matched[0]
                if not isinstance(chosen,str) or not MODEL.fullmatch(chosen):
                    return invalid()
                if item==DEFAULT:
                    if chosen!=self.base_model:
                        return invalid()
                elif item not in data:
                    return invalid("请先保存此模型的凭据。")
                elif body.get("base_url") and body["base_url"].rstrip("/")!=data[item]["endpoint"]:
                    return invalid("端点地址已经变化，请重新保存。")
                db.execute("UPDATE choice SET slug=?,model=? WHERE id=1",(item,chosen))
                return [200,dict(ok=True,provider=item,model=chosen,scope="main",stale_aux=[])]
            if path.startswith("providers/custom-endpoints"):
                return self.custom(db,verb,path,body,data,slug,model)
        return invalid("未开放该模型操作。",403)

    @staticmethod
    def store(db,slug,label,endpoint,key,models,preferred,context):
        db.execute("INSERT OR REPLACE INTO credentials VALUES(?,?,?,?,?,?,?)",
                   (slug,label,endpoint,key,json.dumps(models),preferred,context))

    def remove(self,db,item,active):
        if item==DEFAULT:
            return invalid("不能删除初始配置。")
        if active==item:
            db.execute("UPDATE choice SET slug=?,model=? WHERE id=1",(DEFAULT,self.base_model))
        db.execute("DELETE FROM credentials WHERE slug=?",(item,))
        return [200,dict(ok=True,removed=True)]

    def validate(self,path,body):
        if path=="providers/validate":
            spec=CATALOG.get(BY_NAME.get(body.get("key")))
            if not spec:
                return invalid("该服务商尚未配置网络出口。")
            target,key=spec.endpoint,body.get("value")
            if "stored" in body:
                if body["stored"] is not True or set(body)!={"key","stored"}:
                    return invalid()
                # A saved credential is usable only for its own metadata endpoint.
                # Do not hold the write lock while waiting on the provider.
                with closing(sqlite3.connect(self.path)) as db:
                    saved=db.execute("SELECT secret FROM credentials WHERE slug=? AND endpoint=?",
                                     (BY_NAME[body["key"]],target)).fetchone()
                if not saved:
                    return invalid("请先保存此服务商的密钥。",404)
                key=saved[0]
        else:
            target=body.get("base_url","").rstrip("/")
            key=body.get("api_key")
            if not key and body.get("id"):
                with closing(sqlite3.connect(self.path)) as db:
                    record=db.execute("SELECT secret FROM credentials WHERE slug=? AND endpoint=?",
                                      (body["id"],target)).fetchone()
                    key=record[0] if record and body["id"].startswith("custom-") else None
        ok,reachable,models,message=query_models(self.network,target,key)
        if ok and path=="providers/validate":
            with self.lock, closing(sqlite3.connect(self.path)) as db, db:
                changed=db.execute("UPDATE credentials SET models=?,preferred=? WHERE slug=? AND secret=? AND endpoint=?",
                                   (json.dumps(models),models[0],BY_NAME[body["key"]],key,target)).rowcount
                if body.get("stored") and changed!=1:
                    return invalid("验证期间密钥已更新，请重新测试。",409)
        return [200,dict(ok=ok,reachable=reachable,message=message,models=models)]

    def custom(self,db,verb,path,body,rows,active,model):
        import secrets
        parts=path.split("/")
        if len(parts)>2:
            item=parts[2]
            if not item.startswith("custom-") or item not in rows:
                return invalid("未找到这个端点。",404)
            if verb=="DELETE" and len(parts)==3:
                return self.remove(db,item,active)
            if verb=="POST" and parts[3:]==["activate"]:
                active=item
                model=rows[item]["preferred"]
                db.execute("UPDATE choice SET slug=?,model=? WHERE id=1",(item,model))
            else:
                return invalid()
        elif verb=="POST":
            item=body.get("id") or ("custom-"+secrets.token_hex(8))
            if not item.startswith("custom-") or not IDENTIFIER.fullmatch(item):
                return invalid()
            target=body.get("base_url","").rstrip("/")
            name=body.get("name","").strip()
            if target not in ENDPOINTS:
                return invalid("请使用已登记的 HTTPS 模型端点。新域名需先在网络服务中单独授权。")
            if body.get("api_mode") not in ("","chat_completions",None):
                return invalid("云端支持 Chat Completions 兼容接口。")
            key=body.get("api_key")
            if not key:
                previous=db.execute("SELECT secret FROM credentials WHERE slug=? AND endpoint=?",(item,target)).fetchone()
                key=previous[0] if previous else None
            preferred=body.get("model","")
            context=body.get("context_length") or None
            if context is not None and (type(context)!=int or not 512<=context<=10000000):
                return invalid("请检查上下文长度。")
            if not 1<=len(name)<=60 or not name.isprintable() or not valid_key(key) or not MODEL.fullmatch(preferred):
                return invalid()
            models=model_list([preferred,*body.get("models",[])])
            self.store(db,item,name,target,key,models,preferred,context)
            rows[item]=dict(label=name,endpoint=target,models=json.dumps(models),preferred=preferred,context=context)
            if body.get("make_default") is True or active==item:
                active,model=item,preferred
                db.execute("UPDATE choice SET slug=?,model=? WHERE id=1",(active,model))
        elif verb!="GET":
            return invalid()
        result=dict(ok=True,endpoints=[
            dict(name=row["label"],id=k,base_url=row["endpoint"],model=row["preferred"],models=json.loads(row["models"]),
                 has_api_key=True,api_key_preview=MASK,is_current=k==active,api_mode="chat_completions",context_length=row["context"],
                 source="providers",discover_models=False)
            for k,row in rows.items() if k.startswith("custom-")],
            current=dict(provider=active,model=model,base_url=rows.get(active,{}).get("endpoint","")))
        if verb=="POST":
            result["id"]=item
        return [200,result]
