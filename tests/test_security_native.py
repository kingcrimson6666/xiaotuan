import asyncio
from importlib.util import find_spec
import unittest

from deploy import native_desktop_session as desktop
from security import native_relay
from security.native_relay import NativeGrants, permitted_frame


class NativeAuthorization(unittest.IsolatedAsyncioTestCase):
    def test_secure_control_never_falls_back_to_an_operator_token_or_raw_gateway(self):
        config = {"accounts": {"owner": {"token": "legacy", "hermes_home": "/fake-owner"}},
                  "security": {"enabled": True, "device_tokens": [
                      {"account": "owner", "device_id": "desktop", "token": "synthetic-test-device-key"}
                  ]}}
        with self.assertRaises(RuntimeError):
            desktop.credential_for(config, None)
        self.assertEqual(desktop.credential_for(config, "desktop"), ("owner", "synthetic-test-device-key"))
        self.assertEqual(desktop.credential_for({"accounts": config["accounts"]}, None), ("owner", "legacy"))
        with self.assertRaises(RuntimeError):
            desktop.relay_port_for(config, "owner", 12345)

    async def test_lease_denies_replay_and_closes_on_revocation(self):
        active = {("a", "desktop"), ("b", "desktop")}
        registry = NativeGrants(lambda account, device: (account, device) in active)
        key = registry.issue("a", "desktop")
        lease = registry.take(key)
        self.assertTrue(lease.allowed())
        self.assertIsNone(registry.take(key))
        waiting = asyncio.create_task(lease.wait_until_revoked(interval=0.005))
        active.remove(("a", "desktop"))
        await asyncio.wait_for(waiting, timeout=1)
        self.assertFalse(lease.allowed())
        self.assertTrue(registry.take(registry.issue("b", "desktop")).allowed())

    def test_native_create_keeps_the_same_restricted_tool_policy(self):
        create = {"jsonrpc": "2.0", "id": 1, "method": "session.create",
                  "params": {"toolsets": ["some-connector"], "request_id": "fresh", "profile": "default"}}
        self.assertEqual(permitted_frame(create)["params"]["toolsets"], [])
        create["params"]["profile"] = "another-account"
        self.assertIsNone(permitted_frame(create))
        self.assertIsNone(permitted_frame({"jsonrpc": "2.0", "id": 2, "method": "approval.respond", "params": {}}))

    def test_setup_checks_are_scoped_and_return_only_readiness_booleans(self):
        request = {"jsonrpc": "2.0", "id": 3, "method": "setup.runtime_check",
                   "params": {"provider": "unregistered", "profile": "default"}}
        self.assertEqual(permitted_frame(request)["params"], {})
        payload = {"jsonrpc": "2.0", "id": "internal", "result": {
            "ok": True, "provider": "custom", "source": "synthetic marker", "free_tier_route": False}}
        self.assertEqual(native_relay.readiness_response(payload, 3, "setup.runtime_check"),
                         {"jsonrpc": "2.0", "id": 3, "result": {"ok": True, "free_tier_route": False}})
        failure = native_relay.readiness_response({"error": {"message": "synthetic marker"}}, 4, "setup.status")
        self.assertNotIn("synthetic marker", str(failure))

    @unittest.skipUnless(find_spec("aiohttp"), "native relay runtime is required")
    async def test_real_loopback_relay_forwards_restricted_rpc_and_closes_revoked_device(self):
        from aiohttp import ClientSession, WSMsgType, web
        from aiohttp.test_utils import TestServer
        from security.native_relay import PROTOCOL, TICKET_PROTOCOL, native_application

        active = True
        observed = []

        async def gateway(request):
            ws = web.WebSocketResponse(protocols=[PROTOCOL])
            await ws.prepare(request)
            async for message in ws:
                frame = message.json()
                observed.append(frame)
                await ws.send_json({"jsonrpc": "2.0", "id": frame["id"], "result": {"ready": True}})
            return ws

        app = web.Application()
        app.router.add_get("/api/ws", gateway)
        async with TestServer(app) as owner:
            grants = NativeGrants(lambda account, device: active and (account, device) == ("a", "desktop"))
            relay = native_application(str(owner.make_url("/")).rstrip("/"), grants)
            async with TestServer(relay) as server, ClientSession() as client:
                key = grants.issue("a", "desktop")
                async with client.ws_connect(server.make_url("/api/ws"), protocols=[PROTOCOL, TICKET_PROTOCOL + key]) as ws:
                    await ws.send_json({"jsonrpc": "2.0", "id": 1, "method": "session.create",
                                        "params": {"toolsets": ["mock-connector"], "request_id": "one"}})
                    self.assertTrue((await ws.receive_json(timeout=2))["result"]["ready"])
                    self.assertEqual(observed[0]["params"]["toolsets"], [])
                    await ws.send_json({"jsonrpc": "2.0", "id": 2, "method": "approval.respond", "params": {}})
                    self.assertIn("error", await ws.receive_json(timeout=2))
                    self.assertEqual(len(observed), 1)
                    active = False
                    closed = await ws.receive(timeout=2)
                    self.assertIn(closed.type, (WSMsgType.CLOSE, WSMsgType.CLOSED))
