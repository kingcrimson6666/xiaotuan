"""Cloud network broker. Two peer-authenticated channels, no arbitrary CONNECT.

The inference channel dials the system host, or an explicitly enabled catalogue
entry on 443. TLS, payloads and model
credentials stay in the isolated inference credential service. The page channel accepts only catalogued
public resources and returns bounded bytes. No user cookies, headers or bodies.
"""
import argparse
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import selectors
import socket
import socketserver
import ssl
import struct
import threading
import time

from .contracts import SecurityError
from .model_proxy import ProxyConfig, UPSTREAM_TIMEOUT, public_addresses
from .peer_rpc import call, serve
from .sources import MAX_RESPONSE, catalogue, fetch_bytes, resolve_source, source_digest

READ_LIMIT = 768 * 1024
HELLO = b"pa-inference-v1\n"
MANAGED = b"pa-registered-model-v1 "
OPENAI_HOST = "api.openai.com"
MODEL_LINK = "/run/xt-model-link.sock"


def event(target, outcome, started):
    # Only catalogue IDs, not paths, prompts, page contents or authentication data.
    print(json.dumps({"route": target, "outcome": outcome,
                      "elapsed_ms": int((time.monotonic()-started)*1000)}), flush=True)


class PageChannel:
    def __init__(self, path):
        self.path = path

    def __call__(self, entry):
        q = {"source": entry.id, "digest": source_digest(entry), "url": entry.url}
        result = call(self.path, q, limit=READ_LIMIT, timeout=22)
        try:
            blob = base64.b64decode(result["body"], validate=True)
            if (0 < len(blob) <= MAX_RESPONSE and result["digest"] == q["digest"]
                    and hashlib.sha256(blob).hexdigest() == result["sha"]):
                return blob
        except (ValueError, KeyError, TypeError):
            pass
        raise SecurityError(503, "无法核对网页回执")


def page_request(sources, req, *, fetch=fetch_bytes):
    start = time.monotonic()
    target, outcome = "public", "deny"
    try:
        if (type(req) is not dict or set(req) != {"source","digest","url"}
                or not all(type(v) is str and len(v) <= 320 for v in req.values())):
            raise SecurityError(403, "未登记的网络请求")
        entry = resolve_source(sources, req["source"], req["url"])
        if source_digest(entry) != req["digest"]:
            raise SecurityError(403, "资料地址发生变化")
        target, outcome = entry.id, "unavailable"
        blob = fetch(entry)
        if not 0 < len(blob) <= MAX_RESPONSE:
            raise SecurityError(503, "公开网页大小异常")
        outcome = "ok"
        return {"body": base64.b64encode(blob).decode(), "digest": req["digest"],
                "sha": hashlib.sha256(blob).hexdigest()}
    finally:
        event(target, outcome, start)


def dial(host):
    # Never resolve the hostname a second time between validation and connect.
    options = public_addresses(host, 443)
    for address in options[:3]:
        try:
            return socket.create_connection((address, 443), timeout=6)
        except OSError:
            continue
    raise ConnectionError("registered model unavailable")


def _openai_link(login):
    """Only a local proxy password crosses this link. The vault owns end-to-end TLS."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        deadline = time.monotonic() + 6
        sock.settimeout(6)
        sock.connect(MODEL_LINK)
        peer = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        if struct.unpack("3i", peer)[1] != 0:  # root-created systemd socket
            raise ConnectionError("unexpected model link owner")
        sock.sendall(b"CONNECT api.openai.com:443 HTTP/1.1\r\nHost: api.openai.com:443\r\n"
                     b"Proxy-Authorization: Basic " + base64.b64encode(b"xt-model:" + login)
                     + b"\r\n\r\n")
        header = bytearray()
        while b"\r\n\r\n" not in header:
            left = deadline - time.monotonic()
            if left <= 0 or len(header) >= 4096:
                raise ConnectionError("model link handshake limit")
            sock.settimeout(left)
            chunk = sock.recv(4096 - len(header))
            if not chunk:
                raise ConnectionError("model link closed")
            header.extend(chunk)
        # No application bytes can legitimately precede the vault's ClientHello.
        status = header.partition(b"\r\n")[0]
        if (not re.fullmatch(rb"HTTP/1\.[01] 200(?: [\x20-\x7e]*)?", status)
                or header.partition(b"\r\n\r\n")[2]):
            raise ConnectionError("model link declined")
        return sock
    except BaseException:
        sock.close()
        raise


def model_dialer(registered):
    """Opt-in only. Never read generic HTTP_PROXY or fall back on a link failure."""
    mode = os.environ.get("XT_OPENAI_EGRESS", "direct")
    if mode == "direct":
        return dial
    if mode != "local" or OPENAI_HOST not in registered:
        raise ValueError("invalid model egress configuration")
    directory = Path(os.environ["CREDENTIALS_DIRECTORY"])
    login = (directory / "xt_model_login").read_bytes()
    if not re.fullmatch(rb"[0-9a-f]{48}", login):
        raise ValueError("invalid local model link credential")

    def connect(host):
        if host == OPENAI_HOST:
            return _openai_link(login)
        return dial(host)

    return connect


def relay(local, upstream):
    start = time.monotonic()
    budget = {local: 4 << 20, upstream: 8 << 20}
    local.settimeout(25)
    upstream.settimeout(25)
    with selectors.DefaultSelector() as poll:
        poll.register(local, selectors.EVENT_READ, upstream)
        poll.register(upstream, selectors.EVENT_READ, local)
        while time.monotonic()-start < 155:
            ready = poll.select(35)
            if not ready:
                raise TimeoutError()
            for key, _ in ready:
                chunk = key.fileobj.recv(65536)
                if not chunk:
                    return
                budget[key.fileobj] -= len(chunk)
                if budget[key.fileobj] < 0:
                    raise ValueError("model transfer limit")
                key.data.sendall(chunk)
    raise TimeoutError()


def inference_listener(path, proxy_uid, host, *, connect=dial, managed_hosts=()):
    class Listener(socketserver.ThreadingUnixStreamServer):
        daemon_threads = True
        request_queue_size = 12
        slots = threading.BoundedSemaphore(8)

        def verify_request(self, conn, address):
            peer = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
            return peer == proxy_uid and self.slots.acquire(blocking=False)

        def process_request_thread(self, *args):
            try:
                super().process_request_thread(*args)
            finally:
                self.slots.release()

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            started = time.monotonic()
            verdict = "deny"
            try:
                self.request.settimeout(4)
                with self.request.makefile("rb", buffering=0) as stream:
                    handshake = stream.readline(300 if managed_hosts else len(HELLO)+1)
                if handshake == HELLO:
                    destination=host
                elif managed_hosts and handshake.startswith(MANAGED) and handshake.endswith(b"\n"):
                    destination=handshake[len(MANAGED):-1].decode("ascii")
                    if destination not in managed_hosts:
                        return
                else:
                    return
                verdict = "unavailable"
                with connect(destination) as upstream:
                    self.request.sendall(b"1")
                    relay(self.request, upstream)
                    verdict = "closed"
            except (ValueError, TimeoutError, OSError):
                return
            finally:
                event("inference", verdict, started)
    return Listener(str(path), Handler)


class InferenceConnection(http.client.HTTPSConnection):
    def __init__(self, path, host, *, registered=False):
        super().__init__(host, 443, timeout=UPSTREAM_TIMEOUT, context=ssl.create_default_context())
        self.path = path
        self.registered = registered

    def connect(self):
        raw = socket.socket(socket.AF_UNIX)
        try:
            raw.settimeout(self.timeout)
            raw.connect(str(self.path))
            raw.sendall(MANAGED+self.host.encode("ascii")+b"\n" if self.registered else HELLO)
            if raw.recv(1) != b"1":
                raise ConnectionError("network broker unavailable")
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def connector(path, expected, *, managed_hosts=()):
    def connect(host, port):
        if port != 443 or (host != expected and host not in managed_hosts):
            raise ValueError("unregistered inference destination")
        return InferenceConnection(path, host, registered=host!=expected)
    return connect


def main():
    p = argparse.ArgumentParser()
    for label in ("proxy", "source"):
        p.add_argument("--" + label + "-uid", required=True, type=int)
        p.add_argument("--" + label + "-socket", required=True, type=Path)
    p.add_argument("--socket-gid", type=int, required=True)
    p.add_argument("--catalogue", type=Path, required=True)
    p.add_argument("--model-config", type=Path, required=True)
    p.add_argument("--managed-models", action="store_true")
    a = p.parse_args()
    identities = {os.geteuid(), a.proxy_uid, a.source_uid}
    if (len(identities) != 3 or min(*identities,a.socket_gid) <= 0
            or not all(path.is_absolute() for path in (a.proxy_socket,a.source_socket,a.model_config,a.catalogue))):
        p.error("separate identities and absolute paths required")
    os.umask(0o077)
    config = ProxyConfig(**json.loads(a.model_config.read_bytes()))
    sources = catalogue(a.catalogue)
    registered=()
    if a.managed_models:
        from .native_models import HOSTS
        registered=HOSTS
    with serve(a.source_socket, {a.source_uid}, lambda req: page_request(sources, req),
               limit=READ_LIMIT, parallel=2) as pages, \
            inference_listener(a.proxy_socket, a.proxy_uid, config.host,
                               connect=model_dialer(registered), managed_hosts=registered) as model:
        for sock in (a.source_socket, a.proxy_socket):
            os.chown(sock, -1, a.socket_gid)
            os.chmod(sock, 0o660)
        t = threading.Thread(target=model.serve_forever, daemon=True)
        t.start()
        try:
            pages.serve_forever()
        finally:
            model.shutdown()
            t.join(2)


if __name__ == "__main__":
    main()
