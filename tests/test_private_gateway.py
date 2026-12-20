from contextlib import asynccontextmanager
from io import BytesIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hermes_backend import HermesBackend
from deploy import native_desktop_session as desktop


class PrivateGatewayTests(unittest.IsolatedAsyncioTestCase):
    def config(self, directory, *, route=None):
        account = {"hermes_home": str(Path(directory) / "private-home")}
        if route is not None:
            account["gateway_transport"] = route
        return {"database": str(Path(directory) / "workspace.sqlite"),
                "security": {"enabled": True}, "accounts": {"a": account}}

    async def test_missing_private_route_never_attaches_on_host(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = HermesBackend(self.config(directory))
            with patch.object(backend, "_attach", side_effect=AssertionError("host attach called")):
                with self.assertRaisesRegex(RuntimeError, "账户缺少私有 Hermes 传输"):
                    async with backend._connect("a"):
                        self.fail("connected with no private route")

    async def test_configured_product_connection_uses_only_private_socket(self):
        with tempfile.TemporaryDirectory() as directory:
            route = {"broker_socket": str(Path(directory) / "broker.sock"),
                     "gateway_socket": str(Path(directory) / "gateway.sock")}
            backend = HermesBackend(self.config(directory, route=route))
            observed = []

            @asynccontextmanager
            async def connect(path, **kwargs):
                observed.append((path, kwargs["uri"], kwargs["subprotocols"]))
                yield SimpleNamespace(subprotocol=kwargs["subprotocols"][0])

            with patch.dict("sys.modules", {"websockets": SimpleNamespace(unix_connect=connect)}), \
                    patch.object(backend, "_attach", side_effect=AssertionError("host attach called")), \
                    patch("security.gateway_transport.PrivateGateway.request", return_value="only-once") as broker:
                async with backend._connect("a") as rpc:
                    self.assertEqual(rpc.socket.subprotocol, "hermes-gateway-v1")
                broker.assert_called_once_with("mint", purpose="interactive")
            self.assertEqual(observed, [(route["gateway_socket"], "ws://127.0.0.1/api/ws",
                                         ["hermes-gateway-v1", "hermes-gateway-ticket.only-once"])])

    def test_revoked_device_never_mints_another_ticket(self):
        config = {
            "accounts": {"a": {"hermes_home": str(Path.cwd() / "private-home"),
                               "gateway_transport": {"broker_socket": str(Path.cwd() / "broker.sock"),
                                                     "gateway_socket": str(Path.cwd() / "gateway.sock")}}},
            "security": {"enabled": True, "socket": "authority.sock",
                         "device_tokens": [{"account": "a", "device_id": "device", "token": "synthetic-token"}],
                         "native_relays": {"a": {"port": 22863, "registration_socket": "registration.sock"}}},
        }
        request = {"id": 1, "purpose": "interactive", "profile": "default"}
        stdin = SimpleNamespace(buffer=BytesIO(json.dumps(request).encode() + b"\n"))
        with patch("sys.argv", ["helper", "--device", "device"]), patch("sys.stdin", stdin), \
                patch.object(Path, "read_text", return_value=json.dumps(config)), \
                patch.object(desktop, "discover", side_effect=AssertionError("host discovery called")), \
                patch.object(desktop, "login", return_value="test-cookie"), patch.object(desktop, "emit") as emit, \
                patch("security.ipc.AuthorityClient") as authority, \
                patch("security.gateway_transport.PrivateGateway.request", return_value={"gatewayPort": 9121,
                                                                                         "instance_id": "current"}) as broker:
            authority.return_value.device_active.return_value = False
            desktop.main()
            broker.assert_called_once_with("describe")
            self.assertEqual(emit.call_args.args[0], {"id": 1, "error": "unavailable"})

    def test_broker_denies_other_profile_and_unrestricted_ticket_purpose(self):
        from security.gateway_transport import GatewayBroker

        home = Path("/synthetic/home")
        broker = GatewayBroker(home, 9121, product_uid=42, helper_uid=43)
        with patch("deploy.native_desktop_session.discover") as discover, \
                patch("security.gateway_transport.mint_profile_ticket") as mint:
            for request in (
                {"method": "mint", "home": str(home), "purpose": "native-profile-create"},
                {"method": "mint", "home": "/other/home", "purpose": "interactive"},
                {"method": "mint", "home": str(home), "purpose": "interactive", "scope": "host"},
            ):
                with self.assertRaises(PermissionError):
                    broker.dispatch(request, 43)
            discover.assert_not_called()
            mint.assert_not_called()

    def test_broker_fences_runtime_changes_and_checks_principal(self):
        from security.gateway_transport import GatewayBroker

        home = Path("/synthetic/home")
        broker = GatewayBroker(home, 9121, product_uid=42, helper_uid=43)
        endpoint = SimpleNamespace(profile_id=str(home), instance_id="current", authority_epoch="epoch",
                                   capabilities={"session-authority-v1"})
        request = {"method": "mint", "home": str(home), "purpose": "interactive"}
        with patch("deploy.native_desktop_session.discover", return_value=(endpoint, 9121)), \
                patch("security.gateway_transport.mint_profile_ticket", return_value="synthetic-ticket") as mint:
            with self.assertRaises(PermissionError):
                broker.dispatch(request, 99)
            with self.assertRaises(PermissionError):
                broker.dispatch({"method": "inventory", "home": str(home)}, 43)
            with self.assertRaises(PermissionError):
                broker.dispatch({**request, "instance_id": "previous"}, 43)
            mint.assert_not_called()
            self.assertEqual(broker.dispatch({**request, "instance_id": "current"}, 43), "synthetic-ticket")
            mint.assert_called_once_with(home, endpoint, "interactive")

    def test_slow_owner_budget_applies_only_to_bound_native_reads(self):
        from security.gateway_transport import GatewayBroker

        home = Path("/synthetic/home")
        owner = SimpleNamespace(instance_id="current")
        broker = GatewayBroker(home, 9121, product_uid=42, helper_uid=43)
        base = {"home": str(home), "method": "mint", "purpose": "native-http"}
        with patch("deploy.native_desktop_session.discover", return_value=(owner, 9121)) as discover, \
                patch("security.gateway_transport.mint_profile_ticket", return_value="one-ticket") as mint:
            self.assertEqual(broker.dispatch(dict(base, instance_id="current"), 43), "one-ticket")
            discover.assert_called_once_with(home, timeout=4.0)
            mint.assert_called_once_with(home, owner, "native-http")
            mint.reset_mock()
            with self.assertRaises(PermissionError):
                broker.dispatch(dict(base, instance_id="old"), 43)
            mint.assert_not_called()
            for other in (base, dict(base, instance_id="current", purpose="interactive"),
                          {"method": "describe", "home": str(home)}):
                discover.reset_mock()
                if other["method"] == "describe":
                    owner.profile_id = str(home)
                    owner.runtime_protocol = 1
                    owner.capabilities = {"session-authority-v1"}
                    owner.authority_epoch = "epoch"
                broker.dispatch(other, 43)
                discover.assert_called_once_with(home)

    def test_describe_recovers_only_from_a_control_timeout(self):
        from security.gateway_transport import GatewayBroker
        home = Path("/synthetic/home")
        owner = SimpleNamespace(instance_id="current", profile_id=str(home), runtime_protocol=1,
                                capabilities={"session-authority-v1"}, authority_epoch="e")
        broker = GatewayBroker(home, 9121, product_uid=42, helper_uid=43)
        describe={"method":"describe","home":str(home)}
        for reason, method, success in (("control_timeout","describe",True),
                ("invalid_control_peer","describe",False),("control_timeout","mint",False)):
            error = RuntimeError("owner unavailable")
            error.control_state = reason
            with patch("deploy.native_desktop_session.discover",side_effect=[error,(owner,9121)]) as read, \
                    patch("security.gateway_transport.mint_profile_ticket") as mint:
                if success:
                    self.assertEqual(broker.dispatch(describe,43)["instance_id"],"current")
                    self.assertEqual(read.call_count,2)
                    read.assert_called_with(home,timeout=3.0)
                else:
                    with self.assertRaises(RuntimeError):
                        broker.dispatch(describe if method=="describe" else dict(describe,method=method,purpose="interactive"),43)
                    self.assertEqual(read.call_count,1)
                mint.assert_not_called()

    def test_native_read_device_revocation_has_no_retryable_grant(self):
        config = {
            "accounts": {"a": {"token":"test", "hermes_home":str(Path.cwd()),
                "gateway_transport":{"broker_socket":str(Path.cwd() / "broker"),
                                     "gateway_socket":str(Path.cwd() / "gateway")}}},
            "security":{"enabled":True,"socket":"private",
                        "device_tokens":[{"account":"a","device_id":"d","token":"local-synthetic"}],
                        "native_relays":{"a":{"port":22863,"registration_socket":"local"}}},
        }
        stdin = SimpleNamespace(buffer=BytesIO(b'{"id":7,"purpose":"native-http","profile":"default"}\n'))
        with patch("sys.argv",["helper","--device","d"]), patch("sys.stdin",stdin), \
                patch.object(Path,"read_text",return_value=json.dumps(config)), \
                patch.object(desktop,"login",return_value="local-synthetic-cookie"),patch.object(desktop,"emit") as emit, \
                patch("security.ipc.AuthorityClient") as authority, \
                patch("security.gateway_transport.PrivateGateway.request",return_value={"gatewayPort":9121,
                                                                                         "instance_id":"now"}) as call:
            authority.return_value.device_active.return_value = False
            desktop.main()
            call.assert_called_once_with("describe")
            self.assertEqual(emit.call_args.args[0], {"id": 7, "error": "denied"})
