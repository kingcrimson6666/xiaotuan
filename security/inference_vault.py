"""Single-purpose model credential holder. Its protocol has no credential read RPC."""
import argparse
import base64
import hashlib
import http.client
import json
import logging
import os
from pathlib import Path
import re
import time

from .contracts import SecurityError
from .model_failure import ModelRejection, NOTICES, check_provider
from .egress import connector
from .model_proxy import (_CREDENTIAL, MAX_REQUEST, MAX_RESPONSE, STREAM_TIMEOUT, ProxyConfig,
                          ROUTE, _validated_body)
from .openai_responses import ResponseTurn, ToolHistory, use_responses
from .peer_rpc import call, run
from .tool_protocol import strict_loads

WIRE_LIMIT = 6 << 20
_LOG = logging.getLogger(__name__)
_ROUTES = logging.getLogger(__name__ + ".route")
_REASONING_MODEL = re.compile(r"^(?:gpt-(?:[5-9]|[1-9]\d+)|o[134])(?:[.-]|$)")
_PERMANENT = frozenset((400, 401, 403, 404, 413, 422))


def _route_receipt(host, model, route, outcome):
    """Opt-in operational proof of the last-mile selection, without request data."""
    if not _ROUTES.isEnabledFor(logging.INFO):
        return
    provider = {"api.openai.com":"openai", "api.deepseek.com":"deepseek"}.get(host, "other")
    model_tag = hashlib.sha256(model.encode("utf-8")).hexdigest()[:16]
    _ROUTES.info("inference_route provider=%s model_tag=%s api=%s outcome=%s",
                 provider, model_tag, "responses" if route == "/v1/responses" else "chat", outcome)


def _provider_body(packet, host, model):
    """Adapt an already validated request without changing its local digest or token cap."""
    approved = strict_loads(packet)
    approved["model"] = model
    if host != "api.deepseek.com":
        approved.pop("thinking", None)
    if host == "api.openai.com" and _REASONING_MODEL.match(model):
        if "max_tokens" in approved:
            approved["max_completion_tokens"] = approved.pop("max_tokens")
        # These models can reject even the sampling defaults sent by older SDKs.
        for key in ("temperature", "top_p", "frequency_penalty", "presence_penalty"):
            approved.pop(key, None)
    return json.dumps(approved, ensure_ascii=False, allow_nan=False).encode("utf8")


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
        self._history = ToolHistory()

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
        phase = "selection"
        try:
            adapter = None
            host,route,secret,wire=self.config.host,ROUTE,self.secret,packet
            model = self.config.model
            selection=self.directory.selected() if self.directory else None
            if selection is not None:
                host,route,model,secret=selection
                if secret.encode() in packet:
                    raise ValueError()
                # Change only the destination and model AFTER the original
                # proxy's schema, toolset, limits and message checks. The
                # caller's request digest continues to identify the input.
                wire = _provider_body(packet, host, model)
            elif host == "api.openai.com":
                wire = _provider_body(packet, host, self.config.model)
            if host == "api.openai.com":
                approved = strict_loads(wire)
                if use_responses(host, route, approved["model"], approved):
                    adapter = ResponseTurn(approved, secret, self._history)
                    try:
                        wire = adapter.body()
                    except ValueError:
                        raise SecurityError(400, "模型不支持本次请求参数") from None
                    route = "/v1/responses"
                    content_type = "application/json"
            if self.secret.encode("ascii") in wire or secret.encode("ascii") in wire:
                raise SecurityError(403, "模型请求未通过核对")
            phase = "connect"
            conn = self.network(host, 443)
            phase = "request"
            conn.request("POST", route, body=wire, headers={
                "Content-Type":"application/json", "Accept":content_type, "Accept-Encoding":"identity",
                "Authorization":"Bearer "+secret})
            phase = "headers"
            resp = conn.getresponse()
            phase = "provider"
            field = check_provider(resp, stream=stream and adapter is None)
            if resp.status in _PERMANENT:
                # Retrying the same rejected input through both SDK and agent
                # only multiplies requests. The peer protocol has one terminal
                # refusal; the provider body never leaves this process.
                _LOG.warning("inference declined status=%d field=%s", resp.status, field or "other")
                raise SecurityError(403, "模型服务拒绝了请求") from None
            if (resp.status != 200 or resp.getheader("Location") or
                    resp.getheader("Content-Type","").partition(";")[0].strip().lower() != content_type or
                    resp.getheader("Content-Encoding","identity").lower() != "identity"):
                raise ValueError()
            phase = "response"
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
            if adapter:
                phase = "adaptation"
                try:
                    buf = adapter.reply(bytes(buf))
                    if len(buf) > MAX_RESPONSE or self.secret.encode("ascii") in buf or secret.encode("ascii") in buf:
                        raise ValueError()
                except ValueError:
                    _LOG.warning("inference declined phase=adaptation")
                    raise SecurityError(403, "模型响应未通过核对") from None
            _route_receipt(host, model, route, "received")
            return {"request_sha":hashlib.sha256(packet).hexdigest(),
                    "reply":base64.b64encode(buf).decode("ascii")}
        except ModelRejection as rejection:
            _route_receipt(host, model, route, rejection.code)
            # The shared peer RPC intentionally coarsens all exceptions. This
            # closed completion variant stays bound to the exact request.
            return {"request_sha":hashlib.sha256(packet).hexdigest(), "failure":rejection.code}
        except (OSError, ValueError, http.client.HTTPException):
            _LOG.warning("inference unavailable phase=%s", phase)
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
    if os.environ.get("PA_ROUTE_RECEIPTS") == "1":
        _ROUTES.addHandler(logging.StreamHandler())
        _ROUTES.setLevel(logging.INFO)
        _ROUTES.propagate = False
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
