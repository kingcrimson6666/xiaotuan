"""OpenAI-compatible text inference adapter from isolated loopback to a fixed Unix relay."""

import http.client
from pathlib import Path
import socket
import time

from .model_failure import ModelRejection, check_relay
from .model_proxy import (BoundedJSONHandler, CHUNK, LimitedHTTPServer, MAX_RESPONSE,
                          RequestError, ROUTE, STREAM_TIMEOUT, UPSTREAM_TIMEOUT)


MODEL_SOCKET = Path("/run/personal-agent-stage3/model.sock")
LOCAL_MODEL = ("127.0.0.1", 9120)


def configure_router_environment(settings, env):
    for key in ("PA_ROUTER_URL", "PA_ROUTER_MODEL", "PA_ROUTER_API_KEY", "PA_ROUTER_SOCKET"):
        env.pop(key, None)
    if settings is None:
        return
    socket_path = settings.get("socket")
    model = settings.get("model")
    if not isinstance(socket_path, str) or not socket_path.startswith("/") or not isinstance(model, str) or not model.strip():
        raise ValueError("Stage-three Router requires an absolute model socket and registered model")
    env["PA_ROUTER_SOCKET"] = socket_path
    env["PA_ROUTER_MODEL"] = model


class ModelUnixConnection(http.client.HTTPConnection):
    def __init__(self, socket_path):
        super().__init__("localhost", timeout=UPSTREAM_TIMEOUT)
        self.socket_path = socket_path

    def connect(self):
        connected = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connected.settimeout(self.timeout)
            connected.connect(str(self.socket_path))
        except OSError:
            connected.close()
            raise
        self.sock = connected


def make_bridge_handler(socket_path, *, connect=ModelUnixConnection):
    class Handler(BoundedJSONHandler):
        def do_POST(self):
            if self.path != ROUTE:
                return self._reject(404, "Route unavailable")
            try:
                body = self._read_request()
            except RequestError as error:
                return self._reject(error.status, str(error))

            connection = None
            started = False
            try:
                connection = connect(socket_path)
                connection.request("POST", ROUTE, body, {"Content-Type": "application/json"})
                response = connection.getresponse()
                if response.status != 200:
                    check_relay(response)
                    status = response.status if response.status in {400, 403, 413, 415} else 502
                    started = True
                    return self._reject(status, "Inference relay declined the request")
                media = response.getheader("Content-Type", "")
                if media == "application/json":
                    data = response.read(MAX_RESPONSE + 1)
                    if len(data) > MAX_RESPONSE:
                        raise ValueError("Response limit exceeded")
                    started = True
                    self._reply(200, media, data)
                elif media == "text/event-stream":
                    started = True
                    self._reply(200, media)
                    self._stream(response)
                else:
                    raise ValueError("Unexpected relay media type")
            except ModelRejection as error:
                self._reply(error.status, "application/json", error.body())
            except (OSError, ValueError, http.client.HTTPException):
                if not started:
                    self._reject(502, "Inference relay unavailable")
            finally:
                if connection is not None:
                    connection.close()

        def _stream(self, response):
            deadline = time.monotonic() + STREAM_TIMEOUT
            remaining = MAX_RESPONSE
            while remaining > 0 and time.monotonic() < deadline:
                chunk = response.read1(min(CHUNK, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                self.wfile.write(chunk)
                self.wfile.flush()

    return Handler


def loopback_only():
    # Reading the namespace's own proc view needs no NETLINK socket.
    interfaces = Path("/proc/self/net/dev").read_text(encoding="ascii").splitlines()[2:]
    return {line.partition(":")[0].strip() for line in interfaces if ":" in line} == {"lo"}


def main():
    if not loopback_only():
        raise SystemExit("The model adapter requires an isolated loopback network")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(LOCAL_MODEL)
        listener.listen(8)
        with LimitedHTTPServer(listener, make_bridge_handler(MODEL_SOCKET)) as server:
            server.serve_forever()


if __name__ == "__main__":
    main()
