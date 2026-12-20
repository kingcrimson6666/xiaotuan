"""Public read adapters. Only registered, parameterless operations reach the network."""
from dataclasses import dataclass
from html.parser import HTMLParser
import hashlib
import http.client
import json
import re
import socket
import time
from urllib.parse import urlsplit

from .browser_contract import TRIAL_URL, TRIAL_DOC
from .contracts import SecurityError
from .ipc import encode
from .model_proxy import connect_provider
from .tool_protocol import strict_loads

MAX_RESPONSE = 512 * 1024
KEY = re.compile("[a-z][a-z0-9_-]{0,48}")


@dataclass(frozen=True)
class Source:
    id: str
    label: str
    url: str
    mode: str="html"
    prefix: str=""

    def __post_init__(self):
        site=urlsplit(self.url)
        if (not KEY.fullmatch(self.id) or not 1<=len(self.label)<=60 or not site.hostname
                or site.scheme!="https" or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,24}",site.hostname)
                or not re.fullmatch(r"/[A-Za-z0-9._~/-]*",site.path) or ".." in site.path.split("/")
                or self.url!="https://"+site.hostname+site.path or self.mode not in ("html","json","browser")):
            raise ValueError("invalid source")
        if (type(self.prefix) is not str or len(self.url)>320 or "." in site.path.split("/")
                or "//" in site.path or (self.prefix and (
                    self.mode!="browser" or not self.prefix.startswith("/") or not self.prefix.endswith("/")
                    or not site.path.startswith(self.prefix)))):
            raise ValueError("invalid public path policy")

    def public(self):
        value={"id":self.id,"label":self.label,"url":self.url,"mode":self.mode}
        if self.prefix:
            value["prefix"]=self.prefix
        return value


def resolve_source(sources, key, url=None):
    base=sources.get(key) if type(key) is str else None
    if not base:
        raise SecurityError(403,"未登记此公开资料")
    if url is None or url == base.url:
        return base
    if base.prefix and type(url) is str:
        try:
            parsed = urlsplit(url)
            if (parsed.hostname == urlsplit(base.url).hostname and parsed.path.startswith(base.prefix)
                    and parsed.path.endswith(("/",".html",".htm"))):
                return Source(base.id,base.label,url,"browser",base.prefix)
        except ValueError:
            pass
    raise SecurityError(403,"请选择已登记资料目录内的公开页面")


def catalogue(path):
    rows=strict_loads(path.read_bytes())
    if not isinstance(rows,list) or not 1<=len(rows)<=32:
        raise ValueError("invalid catalogue")
    result={}
    for value in rows:
        source=Source(**value)
        if source.id in result:
            raise ValueError("duplicate source")
        result[source.id]=source
    return result


class Extract(HTMLParser):
    SKIP={"script","style","svg","nav","template","noscript","iframe","object","form"}
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.level=0
        self.parts=[]

    def handle_starttag(self,tag,attrs):
        self.level+=int(tag in self.SKIP)

    def handle_endtag(self,tag):
        if tag in self.SKIP:
            self.level=max(0,self.level-1)

    def handle_data(self,data):
        if not self.level:
            self.parts.append(data)


def parse_content(blob,mode):
    data=blob.decode("utf-8-sig")
    if mode=="json":
        text=json.dumps(strict_loads(data),ensure_ascii=False,separators=(",",":"))
    else:
        extract=Extract()
        extract.feed(data)
        extract.close()
        text=" ".join(" ".join(extract.parts).split())
    if not text.strip() or "\x00" in text:
        raise ValueError("empty document")
    return text[:5500],len(text)>5500


def fetch_bytes(source,*,connect=connect_provider):
    """TLS target is constant; never accept headers, paths, query or cookies from the caller."""
    site=urlsplit(source.url)
    connection=None
    try:
        connection=connect(site.hostname,443)
        connection.timeout=8
        deadline=time.monotonic()+12
        fmt="application/json" if source.mode=="json" else "text/html"
        connection.request("GET",site.path,headers={"Accept":fmt,"Accept-Encoding":"identity",
                            "User-Agent":"PersonalAgent-Reader/1.0","Connection":"close"})
        response=connection.getresponse()
        actual=response.getheader("Content-Type","").partition(";")[0].strip().lower()
        if (response.status!=200 or actual!=fmt or response.getheader("Location") or
            response.getheader("Content-Encoding","identity").lower()!="identity"):
            raise ValueError("unexpected upstream response")
        buf=bytearray()
        while time.monotonic() < deadline:
            chunk=response.read1(16384)
            if not chunk:
                if getattr(response,"length",None) not in (None,0):
                    raise ValueError("truncated")
                return bytes(buf)
            buf.extend(chunk)
            if len(buf)>MAX_RESPONSE:
                raise ValueError("size")
        raise TimeoutError()
    except (http.client.HTTPException, OSError, TypeError, ValueError):
        raise SecurityError(503,"暂时无法核实公开资料，未跟随跳转或切换到其他地址") from None
    finally:
        if connection:
            connection.close()


class SourceReader:
    def __init__(self, sources, *, connect=connect_provider, browser=None, channel=None):
        self.channel=channel
        self.sources=sources
        self.connect=connect
        self.browser=browser

    def __call__(self, key, digest, url=None):
        source=resolve_source(self.sources,key,url)
        if not source or digest != source_digest(source):
            raise SecurityError(403,"资料来源未授权或版本已变更")
        if source.mode=="browser" and self.browser is None:
            raise SecurityError(503,"浏览器未启用")
        blob=(TRIAL_DOC if source.mode=="browser" and source.url==TRIAL_URL
              else self.channel(source) if self.channel else fetch_bytes(source,connect=self.connect))
        try:
            if source.mode=="browser":
                text,cut=self.browser(source,blob)
            else:
                text,cut=parse_content(blob,source.mode)
        except (ValueError,TypeError,RecursionError):
            raise SecurityError(503,"公开资料无法解析") from None
        return {"source":"untrusted_web","url":source.url,"label":source.label,
                "text":text,"truncated":cut,"sha256":hashlib.sha256(blob).hexdigest()}


def source_digest(source):
    return hashlib.sha256(encode(source.public())).hexdigest()


class SourceClient:
    def __init__(self,path,sources):
        self.path=path
        self.sources=sources

    def __call__(self,key,digest,url=None):
        source=resolve_source(self.sources,key,url)
        if not source or digest!=source_digest(source):
            raise SecurityError(403,"来源已变更")
        try:
            with socket.socket(socket.AF_UNIX) as sock:
                sock.settimeout(58 if source.mode=="browser" else 24)
                sock.connect(str(self.path))
                sock.sendall(encode({"source":key,"digest":digest,"url":source.url}))
                with sock.makefile("rb") as f:
                    reply=strict_loads(f.readline(65536))
            if (isinstance(reply,dict) and reply.get("url")==source.url
                    and reply.get("source")=="untrusted_web" and isinstance(reply.get("text"),str)):
                return reply
        except (OSError,ValueError):
            pass
        raise SecurityError(503,"来源服务离线或拒绝读取，未访问其他地址")
