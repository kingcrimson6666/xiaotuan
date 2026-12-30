"""The process that speaks to tools cannot read the inference credential."""
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

from security import inference_vault as vault, model_proxy as model, peer_rpc
from security.contracts import SecurityError
from security.tool_protocol import schemas

DEMO = "synthetic-value-for-unit-test"
MODEL = model.ProxyConfig("https://test.invalid" + model.ROUTE, "fixture", 122, 135, ("pa_script",))
TEXT = {"model": "fixture", "messages": [{"role": "user", "content": "hello"}]}
RAW = b'{"choices":[{"message":{"role":"assistant","content":"ok"}}]}'
SSE = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'


def wrap(packet):
    return {"completion": base64.b64encode(packet).decode("ascii")}


class Stub:
    status = 200
    length = None
    closed = False

    def __init__(self, reply=RAW):
        self.headers = {"Content-Type": "application/json"}
        self.reply = reply
        self.requests = []

    def connect(self, host, port):
        if (host, port) != (MODEL.host, 443):
            raise AssertionError("unexpected endpoint")
        return self

    def request(self, method, route, *, body, headers):
        self.requests.append((method, route, body, headers))

    def getresponse(self):
        return self

    def getheader(self, key, default=None):
        return self.headers.get(key, default)

    def read1(self, size):
        data, self.reply = self.reply[:size], self.reply[size:]
        return data

    def close(self):
        self.closed = True


class TestCredentialIsolation(unittest.TestCase):
    def test_tool_request_with_reordered_json(self):
        upstream = Stub(SSE)
        upstream.headers["Content-Type"] = "text/event-stream; charset=utf-8"
        body = model._validated_body(dict(TEXT, tools=schemas(["pa_script"]), stream=True),
                                     MODEL.model, allowed_tools=MODEL.allowed_tools)
        service = vault.CredentialTransport(MODEL, DEMO, upstream.connect)
        response = service(wrap(body))
        self.assertEqual(set(response), {"request_sha", "reply"})
        self.assertEqual(response["request_sha"], hashlib.sha256(body).hexdigest())
        self.assertEqual(base64.b64decode(response["reply"]), SSE)
        self.assertEqual(upstream.requests[0][:3], ("POST", model.ROUTE, body))
        self.assertEqual(upstream.requests[0][3]["Authorization"], "Bearer " + DEMO)
        self.assertTrue(upstream.closed)
        self.assertNotIn(DEMO, repr(response))

    def test_no_read_rpc_or_custom_endpoint(self):
        upstream = Stub()
        service = vault.CredentialTransport(MODEL, DEMO, upstream.connect)
        body = model._validated_body(TEXT, MODEL.model)
        unapproved = dict(TEXT, tools=schemas(["pa_skill"]))
        for invalid in (None, {"read": "model_key"}, {"completion": "@"}, wrap(b"{}"),
                        dict(wrap(body), endpoint="other.invalid"), wrap(body + b"{}"),
                        wrap(body.replace(b"hello", DEMO.encode())), wrap(json.dumps(unapproved).encode()),
                        wrap(json.dumps(dict(TEXT, model="other", max_tokens=12)).encode()),
                        wrap(json.dumps(dict(TEXT, max_tokens=30, thinking={"type": "enabled"})).encode())):
            with self.subTest(invalid=type(invalid)), self.assertRaises(SecurityError) as err:
                service(invalid)
            self.assertEqual(err.exception.status, 403)
        self.assertEqual(upstream.requests, [])

    def test_no_leak_or_untrusted_reply(self):
        for identity in ("credential", "redirect", "gzip", "size", "truncated", "html", "server-error"):
            with self.subTest(identity=identity):
                upstream = Stub()
                if identity == "credential":
                    upstream.reply = b"x" * 8190 + DEMO.encode()
                if identity == "redirect":
                    upstream.headers["Location"] = "https://other.invalid/"
                if identity == "gzip":
                    upstream.headers["Content-Encoding"] = "gzip"
                if identity == "size":
                    upstream.reply = b"x" * (model.MAX_RESPONSE + 1)
                if identity == "truncated":
                    upstream.length = 12
                if identity == "html":
                    upstream.headers["Content-Type"] = "text/html"
                if identity == "server-error":
                    upstream.status = 503
                service = vault.CredentialTransport(MODEL, DEMO, upstream.connect)
                with self.assertRaises(SecurityError) as err:
                    service(wrap(model._validated_body(TEXT, MODEL.model)))
                self.assertEqual(err.exception.status, 503)
                self.assertNotIn(DEMO, str(err.exception))
                self.assertTrue(upstream.closed)

    def test_unauthorized_is_terminal_and_provider_diagnostic_stays_private(self):
        # Unlike a provider outage, repeating the same rejected credential
        # will not recover the turn. The peer protocol exposes one refusal.
        diagnostic = json.dumps({"error": {"message": DEMO, "code": "provider-private"}}).encode()
        upstream = Stub(diagnostic)
        upstream.status = 401
        service = vault.CredentialTransport(MODEL, DEMO, upstream.connect)
        with self.assertLogs("security.inference_vault", level="WARNING") as logs:
            with self.assertRaises(SecurityError) as err:
                service(wrap(model._validated_body(TEXT, MODEL.model)))
        self.assertEqual(err.exception.status, 403)
        self.assertEqual(len(upstream.requests), 1)
        self.assertTrue(upstream.closed)
        self.assertEqual(upstream.reply, diagnostic)
        for field in (DEMO, "provider-private"):
            self.assertNotIn(field, str(err.exception) + str(logs.output))

    def test_deny_mixed_transport(self):
        for credential, detector in ((DEMO, object()), (None, None)):
            with self.assertRaises(ValueError):
                model.make_handler(MODEL, credential, peer_allowed=lambda _: True,
                                   detector=detector, completion=lambda _: RAW)

    def test_bind_reply_to_request(self):
        with patch.object(vault, "call", return_value={"request_sha":"0"*64, "reply":"QQ=="}):
            with self.assertRaises(SecurityError):
                vault.CompletionClient("/not-used")(b"test")

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "Linux credentials required")
    def test_unix_service_and_peer_identity(self):
        for authorized in (True, False):
            with self.subTest(authorized=authorized), tempfile.TemporaryDirectory() as d:
                path = Path(d) / "v"
                upstream = Stub()
                service = vault.CredentialTransport(MODEL, DEMO, upstream.connect)
                body = model._validated_body(TEXT, MODEL.model)
                uid = os.getuid() + int(not authorized)
                with peer_rpc.serve(path, {uid}, service, limit=vault.WIRE_LIMIT) as server:
                    t = threading.Thread(target=server.handle_request, daemon=True)
                    t.start()
                    if authorized:
                        self.assertEqual(vault.CompletionClient(path)(body), RAW)
                    else:
                        with self.assertRaises(SecurityError):
                            vault.CompletionClient(path)(body)
                        self.assertFalse(upstream.requests)
                    t.join(3)

    def test_screen_before_and_after_credential_transport(self):
        for refusal, status in (("inference",403), ("output",403), ("none",200)):
            calls = []
            def detector(kind, text):
                calls.append(kind)
                return "deny" if kind == refusal else "allow"

            def completion(packet):
                calls.append("completion")
                return RAW
            handler = model.make_handler(MODEL, None, peer_allowed=lambda _: True,
                                         detector=detector, completion=completion)
            left, right = socket.socketpair()
            with left, right:
                connection = http.client.HTTPConnection("local")
                connection.sock = left
                connection.request("POST", model.ROUTE, json.dumps(TEXT).encode(),
                                   {"Content-Type":"application/json"})
                if hasattr(socket, "SO_PEERCRED"):
                    handler(right, ("local",0), None)
                else:
                    # This case exercises screening, not Linux peer identity.
                    with patch.object(model, "_peer_check", return_value=lambda _: False):
                        handler(right, ("local",0), None)
                response = connection.getresponse()
                data = response.read()
                self.assertEqual(response.status, status)
                self.assertNotIn(DEMO.encode(), data)
                if status == 200:
                    self.assertEqual(data, RAW)
                self.assertEqual(calls, ["inference"] if refusal=="inference"
                                 else ["inference", "completion", "output"])
