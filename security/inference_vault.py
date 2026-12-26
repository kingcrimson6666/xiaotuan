"""Single-purpose model credential holder. Its protocol has no credential read RPC."""
import argparse
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import time

from .contracts import SecurityError
from .model_failure import ModelRejection, NOTICES, check_provider
from .egress import connector
from .model_proxy import (_CREDENTIAL, MAX_REQUEST, MAX_RESPONSE, STREAM_TIMEOUT, ProxyConfig,
                          ROUTE, _validated_body)
from .peer_rpc import call, run
from .tool_protocol import strict_loads

WIRE_LIMIT = 6 << 20


def decode(value, limit):
    if type(value) is not str or not 1 <= len(value) <= 4*((limit+2)//3):
        raise ValueError()
    data = base64.b64decode(value, validate=True)
    if not 0 < len(data) <= limit:
        raise ValueError()
    return data


class CredentialTransport:
    """Only the local authenticated model proxy can ask for a completion."""
    def __init__(self, config, secret, network, *, directory=None):
        if not _CREDENTIAL.fullmatch(secret):
            raise ValueError("invalid inference credential")
        self.config, self.secret, self.network = config, secret, network
        self.directory = directory

    def validate(self, req):
        if type(req) is not dict or set(req) != {"completion"}:
            raise ValueError()
        packet = decode(req["completion"], MAX_REQUEST*2)
        if self.secret.encode("ascii") in packet:
            raise ValueError()
        data = strict_loads(packet)
        if type(data) is not dict:
            raise ValueError()
        if "thinking" in data:
            if not data.get("tools") or data.pop("thinking") != {"type":"disabled"}:
                raise ValueError()
        canonical = _validated_body(data, self.config.model, allowed_tools=self.config.allowed_tools)
        if strict_loads(canonical) != strict_loads(packet):
            raise ValueError()
        return packet, data.get("stream", False)

    def __call__(self, request):
        try:
            packet, stream = self.validate(request)
        except (ValueError, TypeError, KeyError, RecursionError, UnicodeError):
            raise SecurityError(403, "模型请求未通过核对") from None
        content_type = "text/event-stream" if stream else "application/json"
        conn = None
        try:
            host,route,secret,wire=self.config.host,ROUTE,self.secret,packet
            selection=self.directory.selected() if self.directory else None
            if selection is not None:
                host,route,model,secret=selection
                if secret.encode() in packet:
                    raise ValueError()
                # Change only the destination and model AFTER the original
                # proxy's schema, toolset, limits and message checks. The
                # caller's request digest continues to identify the input.
                approved=strict_loads(packet)
                approved["model"]=model
                if host!="api.deepseek.com":
                    approved.pop("thinking",None)
                wire=json.dumps(approved,ensure_ascii=False,allow_nan=False).encode("utf8")
            conn = self.network(host, 443)
            conn.request("POST", route, body=wire, headers={
                "Content-Type":"application/json", "Accept":content_type, "Accept-Encoding":"identity",
                "Authorization":"Bearer "+secret})
            resp = conn.getresponse()
            check_provider(resp, stream=stream)
            if (resp.status != 200 or resp.getheader("Location") or
                    resp.getheader("Content-Type","").partition(";")[0].strip().lower() != content_type or
                    resp.getheader("Content-Encoding","identity").lower() != "identity"):
                raise ValueError()
            buf = bytearray()
            deadline = time.monotonic() + STREAM_TIMEOUT
            while time.monotonic() < deadline:
                part = resp.read1(8192)
                if not part:
                    break
                buf.extend(part)
                if len(buf)>MAX_RESPONSE:
                    raise ValueError()
            else:
                raise TimeoutError()
            if (not buf or self.secret.encode("ascii") in buf or secret.encode("ascii") in buf or
                    getattr(resp, "length", None) not in (None,0)):
                raise ValueError()
            return {"request_sha":hashlib.sha256(packet).hexdigest(),
                    "reply":base64.b64encode(buf).decode("ascii")}
        except ModelRejection as rejection:
            # The shared peer RPC intentionally coarsens all exceptions. This
            # closed completion variant stays bound to the exact request.
            return {"request_sha":hashlib.sha256(packet).hexdigest(), "failure":rejection.code}
        except (OSError, ValueError, http.client.HTTPException):
            raise SecurityError(503,"上游模型不可用") from None
        finally:
            if conn is not None:
                conn.close()


class CompletionClient:
    def __init__(self, path):
        self.path=path

    def __call__(self, body):
        req = {"completion":base64.b64encode(body).decode("ascii")}
        result = call(self.path, req, limit=WIRE_LIMIT, timeout=STREAM_TIMEOUT+30)
        if type(result) is not dict or result.get("request_sha") != hashlib.sha256(body).hexdigest():
            raise SecurityError(503,"模型返回与请求不匹配")
        if (set(result) == {"request_sha", "failure"} and isinstance(result["failure"], str)
                and result["failure"] in NOTICES):
            raise ModelRejection(result["failure"])
        if set(result) != {"request_sha", "reply"}:
            raise SecurityError(503,"模型返回与请求不匹配")
        return decode(result["reply"],MAX_RESPONSE)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--config",type=Path,required=True)
    p.add_argument("--proxy-uid",type=int,required=True)
    p.add_argument("--socket",type=Path,required=True)
    p.add_argument("--socket-gid",type=int,required=True)
    p.add_argument("--egress-socket",type=Path,required=True)
    p.add_argument("--owner-directory",type=Path)
    p.add_argument("--owner-config",type=Path)
    p.add_argument("--owner-uid",type=int)
    p.add_argument("--owner-gid",type=int)
    a=p.parse_args()
    if not a.config.is_absolute() or not a.egress_socket.is_absolute():
        p.error("absolute paths required")
    try:
        config=ProxyConfig(**json.loads(a.config.read_bytes()))
        path=Path(os.environ["CREDENTIALS_DIRECTORY"])/"model_key"
        with path.open(encoding="ascii") as src:
            secret=src.read(514).strip()
        directory=None
        network=connector(a.egress_socket,config.host)
        if a.owner_directory:
            from .native_models import HOSTS, ModelDirectory
            from .native_grant import load_pins, SignedOperation
            from .peer_rpc import serve
            import threading

            state=a.owner_directory
            if not (state.is_absolute() and a.owner_config and a.owner_uid and a.owner_gid
                    and a.owner_uid not in (os.geteuid(),a.proxy_uid) and state.is_dir()
                    and state.stat().st_uid==os.geteuid() and not state.stat().st_mode & 0o077):
                raise ValueError()
            os.umask(0o077)
            network=connector(a.egress_socket,config.host,managed_hosts=HOSTS)
            directory=ModelDirectory(state/"directory.db",config.model,network)
            operation=SignedOperation(load_pins(a.owner_config),state/"changes.db",directory)
            path=a.socket.with_name("owners.sock")
            listener=serve(path,{a.owner_uid},operation,limit=370000,parallel=3)
            os.chown(path,-1,a.owner_gid)
            os.chmod(path,0o660)
            threading.Thread(target=listener.serve_forever,daemon=True).start()
        broker=CredentialTransport(config,secret,network,directory=directory)
    except (KeyError, OSError, ValueError, TypeError):
        raise SystemExit("model service not configured") from None
    run(a.socket,{a.proxy_uid},a.socket_gid,broker,limit=WIRE_LIMIT,parallel=6)


if __name__=="__main__":
    main()
