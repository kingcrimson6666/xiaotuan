"""A model-only HTTPS relay for an authenticated Linux runtime socket."""

import argparse
from dataclasses import dataclass
import http.client
from http.server import BaseHTTPRequestHandler
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
from socketserver import BaseServer, TCPServer, ThreadingMixIn
import ssl
import struct
import threading
import time
from urllib.parse import urlsplit

from .model_failure import ModelRejection, check_provider


ROUTE = "/v1/chat/completions"
MAX_REQUEST = 262144
MAX_RESPONSE = 4 * 1024 * 1024
MAX_TOKENS = 4096
UPSTREAM_TIMEOUT = 25
STREAM_TIMEOUT = 180
CHUNK = 8192
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_CREDENTIAL = re.compile(r"[A-Za-z0-9._~+/=-]{1,512}")
_SAMPLING = {"temperature": (0, 2), "top_p": (0, 1), "frequency_penalty": (-2, 2),
             "presence_penalty": (-2, 2)}
_MESSAGE_FIELDS = {"role", "content"}
_ASSISTANT_TRACE_FIELDS = {"reasoning", "reasoning_content"}
_OPTIONS = set(_SAMPLING) | {"model", "messages", "stream", "stream_options", "max_tokens",
                             "max_completion_tokens", "stop", "response_format", "n", "tools", "reasoning_effort"}


@dataclass(frozen=True)
class ProxyConfig:
    endpoint: str
    model: str
    runtime_uid: int
    router_uid: int | None = None
    allowed_tools: tuple = ()

    def __post_init__(self):
        if self.allowed_tools:
            from .tool_protocol import CATALOG
            if (not isinstance(self.allowed_tools, (list, tuple))
                    or any(type(n) is not str or n not in CATALOG for n in self.allowed_tools)
                    or len(set(self.allowed_tools)) != len(self.allowed_tools)):
                raise ValueError("Unregistered tool")
            object.__setattr__(self, "allowed_tools", tuple(self.allowed_tools))
        parsed = urlsplit(self.endpoint)
        host = parsed.hostname or ""
        if (self.endpoint != f"https://{host}{ROUTE}" or len(host) > 253 or "." not in host
                or any(not _DNS_LABEL.fullmatch(label) for label in host.split("."))):
            raise ValueError("A fixed HTTPS model completion endpoint is required")
        if not isinstance(self.model, str) or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,128}", self.model):
            raise ValueError("A single registered model is required")
        if type(self.runtime_uid) is not int or self.runtime_uid <= 0:
            raise ValueError("An unprivileged runtime UID is required")
        if self.router_uid is not None and (type(self.router_uid) is not int or self.router_uid <= 0
                                            or self.router_uid == self.runtime_uid):
            raise ValueError("The Router requires a distinct unprivileged UID")

    @property
    def host(self):
        return urlsplit(self.endpoint).hostname


def public_addresses(host, port):
    resolved = []
    for _, _, _, _, sockaddr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        address = ipaddress.ip_address(sockaddr[0])
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        if not address.is_global or address.is_multicast or address.is_reserved:
            raise ValueError("The registered upstream did not resolve exclusively to public addresses")
        resolved.append(str(address))
    if not resolved:
        raise ValueError("The registered upstream has no address")
    return tuple(dict.fromkeys(resolved))


def connect_provider(host, port):
    pinned = public_addresses(host, port)[0]
    connection = http.client.HTTPSConnection(host, port, timeout=UPSTREAM_TIMEOUT,
                                               context=ssl.create_default_context())

    def dial(_address, timeout, source_address):
        # HTTPSConnection still uses the registered name for SNI and certificate verification.
        return socket.create_connection((pinned, port), timeout, source_address)

    connection._create_connection = dial
    return connection


def _message_is_text(message):
    if (not isinstance(message, dict) or not _MESSAGE_FIELDS <= message.keys()
            or message["role"] not in ("system", "developer", "user", "assistant")):
        return False
    extra = message.keys() - _MESSAGE_FIELDS
    if extra and (message["role"] != "assistant" or not extra <= _ASSISTANT_TRACE_FIELDS
                  or any(message[key] is not None and not isinstance(message[key], str) for key in extra)):
        return False
    content = message["content"]
    if isinstance(content, str):
        return True
    return isinstance(content, list) and bool(content) and all(
        isinstance(part, dict) and set(part) == {"type", "text"}
        and part["type"] == "text" and isinstance(part["text"], str) for part in content
    )


def _validated_body(payload, model, *, allowed_tools=()):
    options = _OPTIONS | ({"tool_choice"} if allowed_tools else set())
    if not isinstance(payload, dict) or set(payload) - options or payload.get("model") != model:
        raise ValueError("Unknown model or option")
    messages = payload.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= 200:
        raise ValueError("Invalid messages")
    tool_messages = None
    if payload.get("tools") and allowed_tools:
        from .tool_protocol import tool_turn
        tool_messages = tool_turn(payload, allowed_tools, _message_is_text)
    elif not all(map(_message_is_text, messages)) or payload.get("tools", []) != [] or "tool_choice" in payload:
        raise ValueError("Expected text messages")
    if type(payload.get("stream", False)) is not bool:
        raise ValueError("Unsupported stream or tool request")
    if payload.get("reasoning_effort", "medium") not in ("none", "minimal", "low", "medium", "high", "xhigh"):
        raise ValueError("Unsupported reasoning preference")
    if type(payload.get("n", 1)) is not int or payload.get("n", 1) != 1:
        raise ValueError("Only one completion is available")
    token_fields = [key for key in ("max_tokens", "max_completion_tokens") if key in payload]
    if len(token_fields) > 1 or any(type(payload[key]) is not int or not 1 <= payload[key] <= MAX_TOKENS
                                    for key in token_fields):
        raise ValueError("Invalid token limit")
    for key, (low, high) in _SAMPLING.items():
        if key in payload and (type(payload[key]) not in (int, float) or not low <= payload[key] <= high):
            raise ValueError("Invalid sampling setting")
    if payload.get("response_format", {"type": "text"}) not in ({"type": "text"}, {"type": "json_object"}):
        raise ValueError("Unsupported response format")
    if "stream_options" in payload:
        options = payload["stream_options"]
        if (not payload.get("stream") or not isinstance(options, dict) or set(options) != {"include_usage"}
                or type(options["include_usage"]) is not bool):
            raise ValueError("Invalid stream options")
    if "stop" in payload:
        choices = [payload["stop"]] if isinstance(payload["stop"], str) else payload["stop"]
        if not isinstance(choices, list) or len(choices) > 4 or not all(isinstance(s, str) and len(s) <= 256 for s in choices):
            raise ValueError("Invalid stop sequences")
    # The configured provider keeps its own reasoning policy.
    body = {key: value for key, value in payload.items() if key not in ("tools", "reasoning_effort")}
    if tool_messages is not None:
        body.update(messages=tool_messages, tools=payload["tools"], thinking={"type":"disabled"})
    else:
        body["messages"] = [{"role": message["role"], "content": message["content"]} for message in messages]
    if not token_fields:
        body["max_tokens"] = MAX_TOKENS
    return json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")


def _peer_check(runtime_uid, router_uid=None):
    def allowed(conn):
        size = struct.calcsize("3i")
        _, peer_uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, size))
        return peer_uid in (runtime_uid, router_uid)
    return allowed


class RequestError(ValueError):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


class BoundedJSONHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        # Input, provider body and credentials are never diagnostics.
        pass

    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def _reply(self, status, content_type, content=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if content is not None:
            self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        if content is not None:
            self.wfile.write(content)

    def _reject(self, status, message):
        self._reply(status, "application/json", json.dumps({"error": message}).encode())

    def _read_request(self):
        if (self.headers.get_content_type() != "application/json" or
                self.headers.get("Transfer-Encoding") is not None):
            raise RequestError(415, "Expected a bounded JSON request")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,7}", lengths[0]):
            raise RequestError(400, "Invalid request length")
        length = int(lengths[0])
        if not 1 <= length <= MAX_REQUEST:
            raise RequestError(413, "Request limit exceeded")
        try:
            data = self.rfile.read(length)
        except TimeoutError as error:
            raise RequestError(408, "Incomplete request") from error
        if len(data) != length:
            raise RequestError(400, "Incomplete request")
        return data


def make_handler(config, credential, *, peer_allowed, connect=connect_provider, detector=None, completion=None):
    from .contracts import SecurityError
    if completion is not None:
        if credential is not None or detector is None or not callable(completion) or connect is not connect_provider:
            raise ValueError("A separate credential transport needs screening and exclusive ownership")
        sensitive = None
    else:
        if not isinstance(credential, str) or not _CREDENTIAL.fullmatch(credential):
            raise ValueError("Invalid upstream credential file")
        sensitive = credential.encode("ascii")

    class Handler(BoundedJSONHandler):
        def do_POST(self):
            if not peer_allowed(self.connection):
                return self._reject(403, "Runtime identity denied")
            if self.path != ROUTE:
                return self._reject(404, "Route unavailable")
            try:
                from .tool_protocol import strict_loads
                payload = strict_loads(self._read_request())
                enabled = ()
                if config.allowed_tools and _peer_check(config.runtime_uid)(self.connection):
                    enabled = config.allowed_tools
                request = _validated_body(payload, config.model, allowed_tools=enabled)
                self.protected=False
                if detector is not None:
                    from .inference_guard import check_input
                    self.protected=check_input(detector,request)
                if sensitive and sensitive in request:
                    raise RequestError(400, "Invalid inference request")
            except SecurityError as error:
                return self._reject(error.status,"Inference screening unavailable or refused")
            except RequestError as error:
                return self._reject(error.status, str(error))
            except (ValueError, RecursionError):
                return self._reject(400, "Invalid inference request")
            self._forward(request, payload.get("stream", False))

        def _forward(self, body, stream):
            connection = None
            started = False
            content_type = "text/event-stream" if stream else "application/json"
            try:
                if completion is not None:
                    from .inference_guard import check_output
                    data = completion(body)
                    if type(data) is not bytes or not 0 < len(data) <= MAX_RESPONSE:
                        raise ValueError("Invalid upstream length")
                    check_output(detector, data, stream, self.protected)
                    started = True
                    self._reply(200, content_type, data)
                    return
                connection = connect(config.host, 443)
                connection.request("POST", ROUTE, body=body, headers={"Content-Type": "application/json",
                    "Authorization": "Bearer " + credential, "Accept": content_type, "Accept-Encoding": "identity"})
                response = connection.getresponse()
                check_provider(response, stream=stream)
                returned_type = response.getheader("Content-Type", "").partition(";")[0].strip().lower()
                if response.status != 200 or returned_type != content_type:
                    raise ValueError("Provider failed")
                if detector is not None:
                    from .inference_guard import check_output
                    deadline=time.monotonic()+STREAM_TIMEOUT
                    buf=bytearray()
                    while time.monotonic()<deadline:
                        chunk=response.read1(CHUNK)
                        if not chunk:
                            break
                        buf.extend(chunk)
                        if len(buf)>MAX_RESPONSE:
                            raise ValueError("Model response too large")
                    else:
                        raise TimeoutError()
                    data=bytes(buf)
                    if sensitive in data:
                        raise ValueError("Provider response denied")
                    check_output(detector,data,stream,self.protected)
                    started=True
                    self._reply(200,content_type,data)
                elif stream:
                    started = True
                    self._reply(200, content_type)
                    self._stream(response)
                else:
                    data = response.read(MAX_RESPONSE + 1)
                    if len(data) > MAX_RESPONSE or sensitive in data:
                        raise ValueError("Provider response denied")
                    started = True
                    self._reply(200, content_type, data)
            except ModelRejection as error:
                if not started:
                    self._reply(error.status, "application/json", error.body())
            except SecurityError as error:
                # A screened refusal is terminal. Treating it as 502 sends the same
                # content upstream repeatedly via both SDK and agent-level retries.
                if not started:
                    self._reject(403 if error.status in (400,403) else 503,
                                 "Inference screening unavailable or refused")
            except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
                # Once streaming starts a failed upstream closes the stream.
                if not started:
                    self._reject(502, "Model response unavailable")
            finally:
                if connection is not None:
                    connection.close()

        def _stream(self, response):
            deadline = time.monotonic() + STREAM_TIMEOUT
            seen = 0
            tail = b""
            while time.monotonic() < deadline:
                chunk = response.read1(CHUNK)
                if not chunk:
                    self.wfile.write(tail)
                    return
                seen += len(chunk)
                piece = tail + chunk
                if seen > MAX_RESPONSE or sensitive in piece:
                    return
                # Carry only a possible credential prefix across chunk boundaries.
                keep = min(len(piece), len(sensitive) - 1)
                while keep and not sensitive.startswith(piece[-keep:]):
                    keep -= 1
                cut = len(piece) - keep
                self.wfile.write(piece[:cut])
                self.wfile.flush()
                tail = piece[cut:]

    return Handler


class LimitedHTTPServer(ThreadingMixIn, TCPServer):
    daemon_threads = True

    def __init__(self, listener, handler):
        BaseServer.__init__(self, listener.getsockname(), handler)
        self.socket = listener
        self.slots = threading.BoundedSemaphore(4)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--config", required=True, type=Path)
    args.add_argument("--socket-path", required=True)
    args.add_argument("--detector-socket",type=Path)
    args.add_argument("--egress-socket",type=Path)
    args.add_argument("--vault-socket",type=Path)
    options = args.parse_args()
    if (not hasattr(socket, "SO_PEERCRED") or os.environ.get("LISTEN_PID") != str(os.getpid())
            or os.environ.get("LISTEN_FDS") != "1"):
        args.error("A single authenticated systemd Unix listener is required")
    try:
        config = ProxyConfig(**json.loads(options.config.read_text(encoding="utf-8")))
        completion = None
        credential = None
        if options.vault_socket:
            if (not options.vault_socket.is_absolute() or options.egress_socket or not options.detector_socket
                    or os.environ.get("CREDENTIALS_DIRECTORY")):
                args.error("Use an isolated credential service and a detector for this proxy")
            from .inference_vault import CompletionClient
            completion = CompletionClient(options.vault_socket)
        else:
            credential_dir = Path(os.environ["CREDENTIALS_DIRECTORY"])
            with (credential_dir / "model_key").open(encoding="ascii") as credential_file:
                credential = credential_file.read(514).strip()
        if config.allowed_tools and not options.detector_socket:
            args.error("Tool sessions require a separate content detector")
        detector=None
        if options.detector_socket:
            from .risk import Client
            detector=Client(options.detector_socket)
        connect = connect_provider
        if options.egress_socket:
            from .egress import connector
            if not options.egress_socket.is_absolute():
                args.error("absolute egress socket path required")
            connect = connector(options.egress_socket, config.host)
        handler = make_handler(config, credential, peer_allowed=_peer_check(config.runtime_uid, config.router_uid),
                               detector=detector, connect=connect, completion=completion)
        listener = socket.socket(fileno=3)
        if (listener.family != socket.AF_UNIX or listener.type != socket.SOCK_STREAM or
                not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) or
                listener.getsockname() != options.socket_path):
            listener.close()
            args.error("Unexpected activated listener")
    except (KeyError, TypeError, OSError, ValueError):
        args.error("Invalid model proxy configuration or credential")
    with LimitedHTTPServer(listener, handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
