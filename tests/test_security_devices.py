import http.client
import json
from pathlib import Path
import threading
import unittest

from server import make_server


class DeviceAuthority:
    """Synthetic authority for exercising the product's real HTTP boundary."""

    def __init__(self):
        self.devices = set()
        self.revoked = set()
        self.proposals = []

    def register_device(self, account, device):
        self.devices.add((account, device))

    def device_active(self, account, device):
        principal = account, device
        return principal in self.devices and principal not in self.revoked

    def device_state(self, account, device):
        return {"enabled": True, "device_id": device, "paused": False}

    def propose(self, account, device, body):
        self.proposals.append((account, device, body))
        return {"id": "mock-1", "status": "pending"}

    def controls(self, account, device, body):
        self.revoked.add((account, body["target_id"]))
        return {"status": "revoked"}


class ScopedHttpDevices(unittest.TestCase):
    def setUp(self):
        self.authority = DeviceAuthority()
        self.desktop_key = "synthetic-desktop-" + "a" * 32
        self.web_key = "synthetic-web-" + "b" * 32
        self.alt_key = "synthetic-alternative-" + "c" * 32
        self.server = make_server(("127.0.0.1", 0), None, None, {"a": "operator-key", "b": "alternate-key"}, Path("static"),
                                  security=self.authority, device_tokens=[
            {"account": "a", "device_id": "desktop", "token": self.desktop_key},
            {"account": "a", "device_id": "web", "token": self.web_key},
            {"account": "b", "device_id": "web", "token": self.alt_key},
        ])
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, body=None, cookie=""):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            headers = {"Cookie": cookie, "Content-Type": "application/json"}
            connection.request("GET" if body is None else "POST", "/v1/" + path,
                               None if body is None else json.dumps(body), headers)
            response = connection.getresponse()
            raw_cookie = response.getheader("Set-Cookie", "").partition(";")[0]
            return response.status, raw_cookie, json.loads(response.read())
        finally:
            connection.close()

    def login(self, token):
        status, cookie, _ = self.request("login", {"token": token})
        self.assertEqual(status, 200)
        return cookie

    def test_product_uses_the_authenticated_device_and_ignores_claimed_identity(self):
        cookie = self.login(self.desktop_key)
        status, _, state = self.request("security/status", cookie=cookie)
        self.assertEqual((status, state["enabled"], state["device_id"]), (200, True, "desktop"))
        status, _, _ = self.request("security/proposals", {"account": "b", "device": "web", "body": "draft"}, cookie)
        self.assertEqual(status, 201)
        self.assertEqual(self.authority.proposals, [("a", "desktop", {"body": "draft"})])
        self.assertEqual(self.request("login", {"token": "operator-key"})[0], 401)

    def test_revocation_invalidates_active_cookie_and_device_key_without_affecting_another_account(self):
        desktop, web, another = (self.login(token) for token in (self.desktop_key, self.web_key, self.alt_key))
        status, _, _ = self.request("security/controls", {"action": "revoke_device", "target_id": "desktop",
                                                           "operation_id": "device-revoke-1"}, web)
        self.assertEqual(status, 200)
        self.assertEqual(self.request("security/status", cookie=desktop)[0], 401)
        self.assertEqual(self.request("login", {"token": self.desktop_key})[0], 401)
        self.assertEqual(self.request("security/status", cookie=web)[0], 200)
        self.assertEqual(self.request("security/status", cookie=another)[0], 200)
