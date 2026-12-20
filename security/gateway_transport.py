"""Connect a product account to its isolated Hermes runtime over local sockets."""

import argparse
import json
import os
from pathlib import Path
import socket
import socketserver
import struct
import threading
import time

from .ipc import encode


MAX_REQUEST = 2 * 1024 * 1024
MAX_RESPONSE = 16 * 1024 * 1024
TICKET_PURPOSES = frozenset({"interactive", "native-http"})


class PrivateGateway:
    def __init__(self, settings):
        route = settings.get("gateway_transport")
        if not isinstance(route, dict):
            raise RuntimeError("账户缺少私有 Hermes 传输")
        values = (settings.get("hermes_home"), route.get("broker_socket"), route.get("gateway_socket"))
        if not all(isinstance(value, str) and Path(value).is_absolute() for value in values):
            raise RuntimeError("私有 Hermes 传输路径无效")
        self.home, self.broker_socket, self.gateway_socket = values
        if self.broker_socket == self.gateway_socket:
            raise RuntimeError("私有 Hermes 传输路径无效")

    def request(self, method, **params):
        payload = encode(dict(method=method, home=self.home, **params))
        if len(payload) > MAX_REQUEST:
            raise RuntimeError("私有 Hermes 请求过大")
        try:
            with socket.socket(socket.AF_UNIX) as connection:
                connection.settimeout(12)
                connection.connect(self.broker_socket)
                connection.sendall(payload)
                with connection.makefile("rb") as stream:
                    data = stream.readline(MAX_RESPONSE + 1)
            if len(data) > MAX_RESPONSE or not data.endswith(b"\n"):
                raise ValueError()
            result = json.loads(data)
            if result == {"error": "gateway_denied"}:
                raise PermissionError("运行实例或授权已变化")
            if not isinstance(result, dict) or "value" not in result:
                raise ValueError()
            return result["value"]
        except PermissionError:
            raise
        except (OSError, ValueError) as exc:
            raise RuntimeError("私有 Hermes 网关暂不可用") from exc


def mint_profile_ticket(home, endpoint, purpose):
    from hermes_cli.gateway_client import _session_ticket

    return _session_ticket(home, endpoint, purpose=purpose, scope="profile")


class GatewayBroker:
    """Expose one runtime's profile-scoped admission and read-only projection."""

    def __init__(self, home, port, *, product_uid, helper_uid):
        self.home = home
        self.port = port
        self.product_uid = product_uid
        self.helper_uid = helper_uid

    def dispatch(self, request, uid):
        if (uid not in (self.product_uid, self.helper_uid) or not isinstance(request, dict)
                or request.get("home") != str(self.home)):
            raise PermissionError()
        method = request.get("method")
        keys = set(request) - {"method", "home"}
        if method == "inventory" and not keys and uid == self.product_uid:
            from native_sync import inventory

            return inventory(self.home)
        if method == "lineage" and keys == {"logical", "row_ids"} and uid == self.product_uid:
            from native_sync import compaction_links

            return compaction_links(self.home, request["logical"], request["row_ids"])
        if method == "settled" and keys == {"owners", "seen"} and uid == self.product_uid:
            from native_sync import settled_rows

            owners, seen = request["owners"], request["seen"]
            if (not isinstance(owners, dict) or not isinstance(seen, list)
                    or not all(isinstance(value, str) for value in (*owners.values(), *seen))):
                raise PermissionError()
            return settled_rows(self.home, owners, set(seen))
        if method == "mint" and keys in ({"purpose"}, {"purpose", "instance_id"}):
            if not isinstance(request["purpose"], str) or request["purpose"] not in TICKET_PURPOSES:
                raise PermissionError()
        elif method != "describe" or keys:
            raise PermissionError()

        from deploy.native_desktop_session import discover

        # A busy Hermes owner may temporarily block its shared control loop.
        # Bound the read-only discovery wait below the 10s grant helper deadline
        # even when the separate ticket request needs its full 5s timeout.
        if method == "mint" and request["purpose"] == "native-http" and "instance_id" in request:
            endpoint, port = discover(self.home, timeout=4.0)
        else:
            try:
                endpoint, port = discover(self.home)
            except RuntimeError as exc:
                # Only retry a read of owner identity after a control loop stall.
                # Identity, admission, ticket minting and writes never retry here.
                if method != "describe" or getattr(exc, "control_state", None) != "control_timeout":
                    raise
                endpoint, port = discover(self.home, timeout=3.0)
        if (self.port and port != self.port) or ("instance_id" in request and request["instance_id"] != endpoint.instance_id):
            raise PermissionError()
        if method == "mint":
            return mint_profile_ticket(self.home, endpoint, request["purpose"])
        return {"profile_id": endpoint.profile_id, "instance_id": endpoint.instance_id,
                "runtime_protocol": 1, "capabilities": sorted(endpoint.capabilities),
                "authority_epoch": endpoint.authority_epoch, "gatewayPort": port}


def serve(listener, broker):
    class Handler(socketserver.StreamRequestHandler):
        timeout = 10

        def handle(self):
            try:
                credentials = self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                _, uid, _ = struct.unpack("3i", credentials)
                if uid not in (broker.product_uid, broker.helper_uid):
                    return
                request = self.rfile.readline(MAX_REQUEST + 1)
                if len(request) > MAX_REQUEST or not request.endswith(b"\n"):
                    return
                response = encode({"value": broker.dispatch(json.loads(request), uid)})
                if len(response) > MAX_RESPONSE:
                    raise ValueError()
            except PermissionError:
                response = b'{"error":"gateway_denied"}\n'
            except Exception:
                response = b'{"error":"gateway_unavailable"}\n'
            try:
                self.wfile.write(response)
            except OSError:
                pass

    class Server(socketserver.ThreadingUnixStreamServer):
        daemon_threads = True
        slots = threading.BoundedSemaphore(12)

        def process_request(self, connection, address):
            if not self.slots.acquire(blocking=False):
                self.shutdown_request(connection)
                return
            try:
                super().process_request(connection, address)
            except BaseException:
                self.slots.release()
                raise

        def process_request_thread(self, connection, address):
            try:
                super().process_request_thread(connection, address)
            finally:
                self.slots.release()

    with Server(listener.getsockname(), Handler, bind_and_activate=False) as server:
        server.socket.close()
        server.socket = listener
        server.serve_forever()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--product-uid", type=int, default=0)
    parser.add_argument("--helper-uid", type=int, default=0)
    parser.add_argument("--forward", action="store_true", help="Relay the socket to this profile's current native endpoint")
    options = parser.parse_args()
    activated = os.environ.get("LISTEN_PID") == str(os.getpid()) and os.environ.get("LISTEN_FDS") == "1"
    if options.forward and activated and os.getuid() > 0:
        from deploy.native_desktop_session import discover
        home = options.home.resolve(strict=True)
        for _ in range(100):
            try:
                _, port = discover(home)
            except RuntimeError:
                time.sleep(0.5)
            else:
                binary = "/usr/lib/systemd/systemd-socket-proxyd"
                os.execv(binary, [binary, f"127.0.0.1:{port}"])
        raise SystemExit("阶段三原生 Hermes 端点暂不可用")
    if hasattr(socket, "SO_PEERCRED") and activated and min(options.product_uid, options.helper_uid, os.getuid()) > 0:
        broker = GatewayBroker(options.home.resolve(strict=True), options.port,
                               product_uid=options.product_uid, helper_uid=options.helper_uid)
        with socket.socket(family=socket.AF_UNIX, type=socket.SOCK_STREAM, fileno=3) as listener:
            serve(listener, broker)
        return
    raise SystemExit("私有 Hermes 中继需要 systemd Unix 套接字和专用身份")


if __name__ == "__main__":
    main()
