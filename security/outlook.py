"""Consumer Outlook adapter. No configurable destination or arbitrary bearer request API."""
import base64
import hashlib
import hmac
import re
import secrets
import time
from urllib.parse import urlencode
from uuid import UUID

from .contracts import RECIPIENT, SecurityError, canonical_json
from .model_proxy import connect_provider
from .tool_protocol import strict_loads

LOGIN = "login.microsoftonline.com"
GRAPH = "graph.microsoft.com"
TENANT = "9188040d-6c67-4c5b-b112-36a304b66dad"
ISSUER = f"https://{LOGIN}/{TENANT}/v2.0"
AUTH = f"https://{LOGIN}/consumers/oauth2/v2.0/authorize"
TOKEN = "/consumers/oauth2/v2.0/token"
KEYS = "/consumers/discovery/v2.0/keys"
SEND = "/v1.0/me/sendMail"
SCOPE = "openid email offline_access https://graph.microsoft.com/Mail.Send"
CALLBACK_PORT = 48654
CALLBACK_PATH = "/pa/outlook/return"
REDIRECT = f"http://localhost:{CALLBACK_PORT}{CALLBACK_PATH}"
MAX_BODY = 256*1024
PROVIDER_ROUTES = {
    "keys": (LOGIN, "GET", KEYS, None),
    "token": (LOGIN, "POST", TOKEN, "application/x-www-form-urlencoded"),
    "send": (GRAPH, "POST", SEND, "application/json"),
}


def require(value, message="Microsoft 登录校验失败，请重新连接测试邮箱"):
    if not value:
        raise SecurityError(403, message)


def base64url(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def challenge(verifier):
    return base64url(hashlib.sha256(verifier.encode("ascii")).digest())


def email_address(raw):
    require(type(raw) is str and 1 <= len(raw) <= 254 and RECIPIENT.fullmatch(raw))
    address = raw.lower()
    require(address.rsplit("@",1)[1] in {"outlook.com","hotmail.com","live.com","msn.com",
                                         "outlook.cn","hotmail.co.uk","outlook.jp","hotmail.fr"},
            "请使用已登记的个人 Outlook 测试地址")
    return address


def _request(route, payload=None, bearer=None, *, connect=connect_provider):
    host, method, path, content = PROVIDER_ROUTES[route]
    require((route=="send")==bool(bearer) and (method=="POST")==(payload is not None))
    headers={"Accept":"application/json","Accept-Encoding":"identity","Connection":"close"}
    if content:
        headers["Content-Type"]=content
    if bearer:
        require(type(bearer) is str and 0<len(bearer)<32768 and re.fullmatch("[!-~]+",bearer))
        headers["Authorization"]="Bearer "+bearer
    if payload is not None:
        require(isinstance(payload,bytes) and len(payload)<=MAX_BODY)
    conn=None
    try:
        deadline=time.monotonic()+23
        conn=connect(host,443)
        conn.timeout=10
        conn.request(method,path,body=payload,headers=headers)
        response=conn.getresponse()
        require(not response.getheader("Location"))
        if route=="send":
            # Never replay a POST to infer whether it was processed.
            return response.status==202
        require(response.status==200 and response.getheader("Content-Type","").split(";")[0].strip().lower()
                =="application/json")
        buf=bytearray()
        while time.monotonic()<deadline:
            block=response.read1(16384)
            if not block:
                require(getattr(response,"length",None) in (None,0))
                result=strict_loads(bytes(buf))
                require(isinstance(result,dict))
                return result
            buf.extend(block)
            require(len(buf)<=MAX_BODY)
        raise TimeoutError()
    except SecurityError:
        raise
    except Exception:
        raise SecurityError(503,"Microsoft 服务暂不可用") from None
    finally:
        if conn:
            conn.close()


class Outlook:
    """Authorization codes, refresh tokens and access tokens stay in this service."""
    def __init__(self, client_id, *, transport=_request, clock=time.time):
        require(str(UUID(client_id))==client_id)
        self.client_id=client_id
        self.transport=transport
        self.clock=clock

    def begin(self):
        state=secrets.token_urlsafe(32)
        nonce=secrets.token_urlsafe(32)
        verifier=secrets.token_urlsafe(64)
        query={"client_id":self.client_id,"scope":SCOPE,"redirect_uri":REDIRECT,
               "response_type":"code","response_mode":"query","prompt":"select_account",
               "code_challenge":challenge(verifier),"code_challenge_method":"S256",
               "nonce":nonce,"state":state}
        return AUTH+"?"+urlencode(query),dict(state=state,nonce=nonce,verifier=verifier,expires=self.clock()+480)

    def verify(self, token, nonce=None):
        import jwt
        try:
            require(type(token) is str and 0<len(token)<=32768)
            header=jwt.get_unverified_header(token)
            require(header.get("alg")=="RS256" and isinstance(header.get("kid"),str)
                    and not set(header).intersection({"jku","x5u","crit","jwk"}))
            matches=[k for k in self.transport("keys")["keys"]
                     if k.get("kid")==header["kid"] and k.get("use")=="sig" and k.get("kty")=="RSA"
                     and k.get("alg","RS256")=="RS256"
                     and k.get("issuer",ISSUER).replace("{tenantid}",TENANT)==ISSUER]
            require(len(matches)==1)
            public=jwt.PyJWK.from_dict(matches[0],algorithm="RS256")
            require(public.key.key_size>=2048)
            claims=jwt.decode(token,public.key,algorithms=["RS256"],issuer=ISSUER,
                              audience=self.client_id,options={"strict_aud":True,
                              "require":["sub","exp","iat","nbf","iss","aud","tid"]})
            require(claims["tid"]==TENANT and type(claims["sub"]) is str and claims["sub"])
            if nonce is not None:
                require(hmac.compare_digest(claims.get("nonce",""),nonce))
            return {"subject":claims["sub"],"address":email_address(claims.get("email"))}
        except Exception:
            raise SecurityError(403,"无法核实个人测试邮箱身份，未保存授权") from None

    def _tokens(self, values, *, previous=None, nonce=None):
        data=urlencode(dict(client_id=self.client_id,scope=SCOPE,**values)).encode("ascii")
        reply=self.transport("token",data)
        require(reply.get("token_type","").lower()=="bearer")
        scopes={s.removeprefix("https://graph.microsoft.com/").lower() for s in reply["scope"].split()}
        require("mail.send" in scopes and scopes<= {"mail.send","openid","email","offline_access"},
                "返回的权限与本次测试范围不符")
        if previous is None or reply.get("id_token"):
            identity=self.verify(reply["id_token"],nonce)
            if previous:
                require(identity["subject"]==previous["subject"] and identity["address"]==previous["address"])
        else:
            # A refresh response may omit an ID token. Keep the original verified identity.
            identity={k:previous[k] for k in ("subject","address")}
        access=reply.get("access_token")
        refresh=reply.get("refresh_token") or (previous and previous["refresh"])
        require(all(type(v) is str and 0<len(v)<32768 and re.fullmatch("[!-~]+",v) for v in (access,refresh)))
        ttl=reply["expires_in"]
        require(type(ttl) is int and 60<ttl<=86400)
        return dict(identity,access=access,refresh=refresh,expires=self.clock()+ttl)

    def exchange(self, request, code):
        require(request["expires"]>self.clock() and type(code) is str and 0<len(code)<=8192)
        return self._tokens({"grant_type":"authorization_code","code":code,
                             "redirect_uri":REDIRECT,"code_verifier":request["verifier"]},nonce=request["nonce"])

    def refresh(self, previous):
        return self._tokens({"grant_type":"refresh_token","refresh_token":previous["refresh"]},
                            previous=previous)

    def submit_self(self, credential, envelope, attachment):
        address=credential["address"]
        require(envelope["recipient"]==address==envelope["sender_address"])
        msg={"subject":envelope["subject"],"body":{"contentType":"Text","content":envelope["body"]},
             "toRecipients":[{"emailAddress":{"address":address}}]}
        if attachment is not None:
            msg["attachments"]=[{"@odata.type":"#microsoft.graph.fileAttachment",
                "name":envelope["attachments"][0]["name"],"contentType":"text/plain",
                "contentBytes":base64.b64encode(attachment).decode("ascii")}]
        return self.transport("send",canonical_json({"message":msg,"saveToSentItems":True}).encode(),
                              credential["access"])
