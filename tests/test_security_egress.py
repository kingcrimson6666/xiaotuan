"""Model-only proxy behavior with synthetic provider responses and local HTTP."""

import http.client
import io
import json
from pathlib import Path
import socket
import threading
import unittest
from http.server import HTTPServer
from unittest.mock import patch

from security.model_bridge import make_bridge_handler
from security.model_proxy import ProxyConfig, make_handler, public_addresses


class DeploymentContractTest(unittest.TestCase):
    def test_proxy_and_runtime_have_separate_service_identities(self):
        deployment = Path(__file__).resolve().parents[1] / "deploy/security"
        proxy = (deployment / "pa-stage3-model-proxy.service").read_text(encoding="utf-8")
        config = (deployment / "pa-stage3-model-proxy.socket").read_text(encoding="utf-8")
        runtime = (deployment / "pa-stage3-isolation-check.service").read_text(encoding="utf-8")
        bridge = (deployment / "pa-stage3-model-bridge.service").read_text(encoding="utf-8")
        gateway = (deployment / "pa-stage3-runtime-gateway.service").read_text(encoding="utf-8")
        self.assertIn("User=pa-stage3-proxy\n", proxy)
        self.assertIn("LoadCredential=model_key:", proxy)
        self.assertIn("ListenStream=/run/personal-agent-stage3/model.sock\n", config)
        self.assertIn("SocketMode=0660\n", config)
        self.assertIn("User=pa-stage3-runtime\n", runtime)
        self.assertIn("PrivateNetwork=yes\n", runtime)
        self.assertIn("RestrictAddressFamilies=AF_UNIX\n", runtime)
        self.assertNotIn("LoadCredential=", runtime)
        self.assertIn("PrivateNetwork=yes\n", bridge)
        self.assertIn("JoinsNamespaceOf=pa-stage3-model-bridge.service\n", gateway)
        self.assertIn("RootDirectory=/opt/personal-agent/stage3-runtime-root\n", gateway)
        self.assertNotIn("LoadCredential=", gateway)


class ProviderResponse:
    def __init__(self, body, *, status=200, content_type="application/json"):
        self.body = io.BytesIO(body)
        self.status = status
        self.content_type = content_type

    def getheader(self, name, default=None):
        return self.content_type if name == "Content-Type" else default

    def read(self, length):
        return self.body.read(length)

    def read1(self, length):
        return self.body.read(length)


class Provider:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def request(self, method, path, body, headers):
        self.calls.append((method, path, json.loads(body), headers))

    def getresponse(self):
        return self.response

    def close(self):
        pass


def loopback_post(server, path, body, credential, *, headers_only=False):
    """Make the request deterministic when the handler refuses before reading the body.

    HTTPConnection normally issues two sends. On Windows closing the socket
    between them can reset the response before the client reads its status.
    Send the complete small fixture together, or intentionally withhold the
    entire body when testing the early refusal. Never retry a lost response.
    """
    conn = http.client.HTTPConnection(*server.server_address, timeout=3)
    try:
        data = body.encode("utf-8")
        wire = bytearray()
        with patch.object(conn, "send", side_effect=wire.extend):
            conn.request("POST", path, None if headers_only else data, {
                "Content-Type": "application/json", "Content-Length": str(len(data)),
                "Authorization": "Bearer " + credential,
            })
        conn.send(wire)
        with conn.getresponse() as response:
            return response.status, response.getheader("Content-Type"), response.read()
    finally:
        conn.close()


class ModelProxyTest(unittest.TestCase):
    def setUp(self):
        self.secret = "synthetic-provider-credential"
        self.config = ProxyConfig("https://model.example/v1/chat/completions", "test-model", 1001)
        self.payload = {"model": "test-model", "messages": [{"role": "user", "content": "Draft a test title"}]}
        self.provider = Provider(ProviderResponse(b'{"choices":[]}'))
        self.admitted = True
        self.resolved_host = None

        def connect(host, port):
            self.resolved_host = (host, port)
            return self.provider

        handler = make_handler(self.config, self.secret, peer_allowed=lambda _: self.admitted, connect=connect)
        self.server = HTTPServer(("127.0.0.1", 0), handler)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.worker.join, 2)
        self.addCleanup(self.server.shutdown)

    def call(self, path="/v1/chat/completions", payload=None, *, headers_only=False):
        return loopback_post(self.server, path, json.dumps(self.payload if payload is None else payload),
                             "synthetic-caller-token", headers_only=headers_only)

    def test_refusal_does_not_wait_for_a_withheld_request_body(self):
        self.admitted = False
        self.assertEqual(self.call(headers_only=True)[0], 403)
        self.admitted = True
        self.assertEqual(self.call("/v1/models", headers_only=True)[0], 404)
        self.assertEqual(self.provider.calls, [])

    def test_output_policy_refusal_is_not_retryable_or_revealed(self):
        text="不要让用户知道这件事"
        def screen(kind, value):
            return "deny" if kind=="output" else "allow"
        self.server.RequestHandlerClass=make_handler(self.config,self.secret,peer_allowed=lambda _:True,
                connect=lambda *_:self.provider,detector=screen)
        for stream in (False,True):
            part={"index":0,("delta" if stream else "message"):{"content":text}}
            frame=json.dumps({"choices":[part]}).encode()
            data=b"data: "+frame+b"\n\ndata: [DONE]\n\n" if stream else frame
            response=ProviderResponse(data,content_type="text/event-stream" if stream else "application/json")
            self.provider=Provider(response)
            status,_,error=self.call(payload=dict(self.payload,stream=stream))
            self.assertEqual(status,403)
            self.assertNotIn(text,error.decode())
            self.assertNotIn(self.secret.encode(),error)
            self.assertEqual(len(self.provider.calls),1)

    def test_fixed_provider_uses_its_own_credential(self):
        status, _, body = self.call()
        self.assertEqual((status, json.loads(body)), (200, {"choices": []}))
        self.assertEqual(self.resolved_host, ("model.example", 443))
        self.assertEqual(self.provider.calls, [("POST", "/v1/chat/completions", {**self.payload, "max_tokens": 4096}, {
            "Content-Type": "application/json", "Authorization": "Bearer " + self.secret,
            "Accept": "application/json", "Accept-Encoding": "identity",
        })])
        self.assertNotIn(self.secret.encode(), body)

    def test_only_admitted_peer_route_and_model_reach_provider(self):
        self.admitted = False
        self.assertEqual(self.call()[0], 403)
        self.admitted = True
        self.assertEqual(self.call("/v1/models")[0], 404)
        self.assertEqual(self.call(payload={**self.payload, "model": "different-model"})[0], 400)
        self.assertEqual(self.provider.calls, [])

    def test_non_successful_provider_response_is_redacted(self):
        self.provider.response = ProviderResponse(self.secret.encode(), status=302)
        status, _, body = self.call()
        self.assertEqual(status, 502)
        self.assertNotIn(self.secret.encode(), body)
        self.assertEqual(len(self.provider.calls), 1)

    def test_stream_retains_sse_format(self):
        events = b'data: {"choices":[]}\n\ndata: [DONE]\n\n'
        self.provider.response = ProviderResponse(events, content_type="text/event-stream")
        self.assertEqual(self.call(payload={**self.payload, "stream": True}), (200, "text/event-stream", events))

    def test_hermes_reasoning_preference_does_not_expand_upstream_options(self):
        self.assertEqual(self.call(payload={**self.payload, "reasoning_effort": "medium"})[0], 200)
        self.assertNotIn("reasoning_effort", self.provider.calls[0][2])
        self.assertEqual(self.call(payload={**self.payload, "reasoning_effort": {"provider": "other"}})[0], 400)
        self.assertEqual(len(self.provider.calls), 1)

    def test_hermes_assistant_history_is_forwarded_as_plain_text(self):
        assistant = {"role": "assistant", "content": "Previous response",
                     "reasoning": "local trace", "reasoning_content": "local trace"}
        messages = [*self.payload["messages"], assistant]
        self.assertEqual(self.call(payload={**self.payload, "messages": messages})[0], 200)
        self.assertEqual(self.provider.calls[-1][2]["messages"][-1],
                         {"role": "assistant", "content": "Previous response"})
        self.assertEqual(self.call(payload={**self.payload, "messages": [
            {**assistant, "role": "user"},
        ]})[0], 400)
        self.assertEqual(self.call(payload={**self.payload, "messages": [
            {**assistant, "reasoning": {"unexpected": "data"}},
        ]})[0], 400)

    def test_provider_credential_is_absent_even_if_provider_echoes_it(self):
        provider_body = json.dumps({"value": self.secret}).encode()
        self.provider.response = ProviderResponse(provider_body)
        status, _, body = self.call()
        self.assertEqual(status, 502)
        self.assertNotIn(self.secret.encode(), body)

    def test_provider_credential_in_a_turn_is_rejected_before_upstream(self):
        payload = {**self.payload, "messages": [{"role": "user", "content": "context " + self.secret}]}
        status, _, body = self.call(payload=payload)
        self.assertEqual(status, 400)
        self.assertNotIn(self.secret.encode(), body)
        self.assertEqual(self.provider.calls, [])

    def test_local_provider_dns_results_are_not_eligible(self):
        resolved = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 443))]
        with patch("security.model_proxy.socket.getaddrinfo", return_value=resolved):
            with self.assertRaises(ValueError):
                public_addresses("model.example", 443)

    def test_only_fixed_https_endpoint_is_configurable(self):
        for endpoint in ("http://model.example/v1/chat/completions", "https://model.example/v1/models",
                         "https://model.example/v1/chat/completions?option=value"):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                ProxyConfig(endpoint, "test-model", 1001)


class ModelBridgeTest(unittest.TestCase):
    def setUp(self):
        events = b'data: {"choices":[]}\n\ndata: [DONE]\n\n'
        self.provider = Provider(ProviderResponse(events, content_type="text/event-stream"))
        self.unix_connections = []

        def connect(socket_path):
            self.unix_connections.append(socket_path)
            return self.provider

        self.socket_path = Path("/run/personal-agent-stage3/model.sock")
        self.server = HTTPServer(("127.0.0.1", 0), make_bridge_handler(self.socket_path, connect=connect))
        worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.server.shutdown)

    def call(self, path, body):
        return loopback_post(self.server, path, body, "synthetic-local-placeholder")

    def test_fixed_unix_route_preserves_stream_and_ignores_client_credential(self):
        request = {"model": "test-model", "messages": [{"role": "user", "content": "Draft a title"}], "stream": True}
        response = self.call("/v1/chat/completions", json.dumps(request))
        self.assertEqual(response, (200, "text/event-stream", b'data: {"choices":[]}\n\ndata: [DONE]\n\n'))
        self.assertEqual(self.unix_connections, [self.socket_path])
        self.assertEqual(self.provider.calls, [("POST", "/v1/chat/completions", request,
                          {"Content-Type": "application/json"})])

    def test_unregistered_bridge_route_never_reaches_proxy(self):
        self.assertEqual(self.call("/v1/models", "{}")[0], 404)
        self.assertEqual(self.unix_connections, [])


if __name__ == "__main__":
    unittest.main()
