"""Synthetic Hermes requests, validated before any provider-specific adaptation."""
import base64
import hashlib
import io
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from security.contracts import SecurityError
from security.inference_vault import CredentialTransport
from security.inference_guard import check_output
from security.model_proxy import MAX_TOKENS, ProxyConfig, ROUTE, _validated_body
from security.native_models import ModelDirectory
from security.tool_protocol import schemas


class _Endpoint:
    def __init__(self):
        self.status = 200
        self.calls = []
        self.stream = False
        self.payload = b'{"choices":[]}'

    def connect(self, host, port):
        self.address = (host, port)
        return self

    def request(self, method, route, body, headers):
        self.calls.append((method, route, json.loads(body)))
        self.body = io.BytesIO(self.payload)

    def getresponse(self):
        return self

    def read1(self, limit):
        return self.body.read(limit)

    def getheader(self, name, default=None):
        if name == "Content-Type":
            return "text/event-stream" if self.stream else "application/json"
        return default

    def close(self):
        pass


class ProviderCompatibility(unittest.TestCase):
    def setUp(self):
        self.endpoint = _Endpoint()
        self.config = ProxyConfig("https://fixture.invalid" + ROUTE, "fixture", 900)
        self.host = "api.openai.com"
        self.model = "gpt-6.2-sol"
        directory = SimpleNamespace(selected=lambda: (self.host, ROUTE, self.model, "provider-fixture-secret"))
        self.vault = CredentialTransport(self.config, "base-fixture-secret", self.endpoint.connect,
                                         directory=directory)

    def send(self, **changes):
        body = dict(model="fixture", messages=[dict(role="user", content="unit test")])
        body.update(changes)
        packet = _validated_body(body, "fixture")
        result = self.vault({"completion": base64.b64encode(packet).decode()})
        self.assertEqual(result["request_sha"], hashlib.sha256(packet).hexdigest())
        self.assertEqual(self.endpoint.address, (self.host, 443))
        return self.endpoint.calls[-1][2]

    def test_default_and_explicit_cap_and_stream(self):
        for self.model in ("gpt-5", "gpt-5-mini", "gpt-6.2-sol", "o3-mini"):
            with self.subTest(model=self.model):
                body = self.send(temperature=0.7, top_p=1, frequency_penalty=0, presence_penalty=0)
                self.assertEqual(set(body), {"model", "messages", "max_completion_tokens"})
                self.assertEqual(body["model"], self.model)
                self.assertEqual(body["max_completion_tokens"], MAX_TOKENS)
                self.assertEqual(self.send(max_tokens=62)["max_completion_tokens"], 62)
                self.assertEqual(self.send(max_completion_tokens=38)["max_completion_tokens"], 38)
        self.endpoint.stream = True
        self.endpoint.payload = b'data: {"choices":[]}\n\ndata: [DONE]\n\n'
        streamed = self.send(stream=True, stream_options={"include_usage": True})
        self.assertTrue(streamed["stream"] and streamed["stream_options"]["include_usage"])

    def test_origin_is_selected_for_each_call_and_never_leaks_input_into_receipts(self):
        with self.assertLogs("security.inference_vault.route",level="INFO") as logs:
            for self.host,self.model in (("api.openai.com","gpt-6.2-sol"),("api.deepseek.com","deepseek-chat"),
                                        ("api.openai.com","gpt-6.2-sol")):
                sent=self.send()
                self.assertEqual(sent["model"],self.model)
                self.assertNotEqual(sent["model"],"fixture")
        self.assertEqual(len(logs.output),3)
        for name,meta in zip(("openai","deepseek","openai"),logs.output):
            self.assertIn("provider="+name+" ",meta)
            self.assertIn("outcome=received",meta)
            for private in ("secret","unit test","fixture","gpt-6.2-sol","deepseek-chat","https://"):
                self.assertNotIn(private,meta)
        self.assertIn(hashlib.sha256(b"gpt-6.2-sol").hexdigest()[:16],logs.output[0])

    def test_declined_selected_model_does_not_fall_back_to_base_provider(self):
        self.endpoint.status=402
        self.endpoint.payload=b'{"error":{"code":"insufficient_quota","message":"private"}}'
        with self.assertLogs("security.inference_vault.route",level="INFO") as logs:
            self.send()
        self.assertEqual(len(self.endpoint.calls),1)
        self.assertEqual(self.endpoint.calls[0][2]["model"],self.model)
        self.assertIn("provider=openai ",logs.output[0])
        self.assertIn("outcome=insufficient_quota",logs.output[0])
        self.assertNotIn("private",logs.output[0])

    def test_other_endpoints_and_legacy_models_keep_sampling(self):
        for self.host, self.model in (("api.deepseek.com", "deepseek-chat"), ("other.invalid", "gpt-5"),
                                      ("api.openai.com", "gpt-4.1")):
            body = self.send(max_tokens=81, temperature=0.4)
            self.assertEqual((body["max_tokens"], body["temperature"]), (81, 0.4))

    def test_validation_still_precedes_provider_adaptation(self):
        for changes in ({"max_tokens": MAX_TOKENS+1}, {"max_tokens": 10, "max_completion_tokens": 18},
                        {"temperature": 88}, {"messages": [{"role": "tool", "content": ""}]}):
            body = dict(model="fixture", messages=[dict(role="user", content="unit test")])
            body.update(changes)
            with self.assertRaises(SecurityError):
                self.vault({"completion": base64.b64encode(json.dumps(body).encode()).decode()})
        self.assertEqual(self.endpoint.calls, [])

    def test_permanent_refusal_does_not_become_retryable_or_leak(self):
        for i, self.endpoint.status in enumerate((400, 401, 403, 404, 413, 422)):
            self.endpoint.payload = b'{"error":{"param":"tools[1].private-name","message":"private-text"}}'
            with self.assertLogs("security.inference_vault", level="WARNING") as logs:
                with self.assertRaises(SecurityError) as exc:
                    self.send()
            self.assertEqual(exc.exception.status, 403)
            self.assertEqual(len(self.endpoint.calls), i+1)
            self.assertNotIn("private", str(exc.exception) + str(logs.output))
            if self.endpoint.status == 400:
                self.assertIn("field=tools", logs.output[0])
        self.endpoint.status = 503
        with self.assertLogs("security.inference_vault", level="WARNING"):
            with self.assertRaises(SecurityError) as exc:
                self.send()
        self.assertEqual(exc.exception.status, 503)


class QueuedModelSwitch(unittest.TestCase):
    """An old transport name can survive in several already prepared requests."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "models.db"
        self.base = "deepseek-v4-flash"
        self.gpt = "gpt-6.2-sol"
        self.config = ProxyConfig("https://api.deepseek.com" + ROUTE, self.base, 900,
                                  allowed_tools=("pa_skills",))
        self.calls = []
        self.ready = None
        self.settings = ModelDirectory(self.db, self.base, self.connect)
        status, _ = self.settings("PUT", "env", {}, {"key":"OPENAI_API_KEY","value":"fixture-gpt-key"})
        self.assertEqual(status, 200)
        self.transport = self.reopen()

    def reopen(self, network=None):
        # A client changing Settings and the vault do not share in-memory state.
        return CredentialTransport(self.config, "fixture-base-key", network or self.connect,
                                   directory=ModelDirectory(self.db, self.base, self.connect))

    def connect(self, host, port):
        self.assertEqual(port, 443)
        endpoint = _Endpoint()
        self.calls.append((host, endpoint))
        if host == "api.deepseek.com":
            # The switch happens AFTER this call was sent, BEFORE the refusal
            # arrives. A late rejection is not a reason to change the new choice.
            endpoint.status = 402
            endpoint.payload = b'{"error":{"code":"insufficient_quota"}}'
            def finish_old_request():
                self.assertEqual(len(endpoint.calls), 1)
                self.choose_gpt()
                return endpoint
            endpoint.getresponse = finish_old_request
        else:
            self.assertEqual(host, "api.openai.com")
            def finish_gpt_request():
                if self.ready:
                    self.ready.wait(timeout=5)
                path = endpoint.calls[0][1]
                if path == "/v1/responses":
                    body = {"status":"completed","output":[{"type":"message","role":"assistant",
                            "content":[{"type":"output_text","text":"ok"}]}]}
                else:
                    self.assertEqual(path, "/v1/chat/completions")
                    body = {"choices":[{"message":{"role":"assistant","content":"ok"}}]}
                endpoint.body = io.BytesIO(json.dumps(body).encode())
                return endpoint
            endpoint.getresponse = finish_gpt_request
        return endpoint

    def choose_gpt(self):
        status, _ = self.settings("POST", "model/set", {}, {
            "provider":"openai-api","model":self.gpt,"scope":"main"})
        self.assertEqual(status, 200)

    def prepare(self, name, tools=False):
        body = {"model":self.base, "messages":[{"role":"user", "content":name}]}
        if tools:
            body["tools"] = schemas(["pa_skills"])
        data = _validated_body(body, self.base, allowed_tools=self.config.allowed_tools)
        return {"completion":base64.b64encode(data).decode()}

    def destinations(self):
        self.assertTrue(all(len(endpoint.calls) == 1 for _, endpoint in self.calls))
        return [(host, path, data["model"]) for host, endpoint in self.calls
                for _, path, data in endpoint.calls]

    def test_delayed_quota_does_not_switch_back_or_replay_queued_calls(self):
        first = self.prepare("first")
        queued = self.prepare("second")
        child = self.prepare("other topic", tools=True)
        self.assertEqual(self.transport(first)["failure"], "insufficient_quota")
        self.assertIn("reply", self.transport(queued))
        self.assertIn("reply", self.reopen()(child))
        self.assertEqual(self.destinations(), [
            ("api.deepseek.com", ROUTE, self.base),
            ("api.openai.com", "/v1/chat/completions", self.gpt),
            ("api.openai.com", "/v1/responses", self.gpt)])

    def test_both_child_requests_follow_gpt_even_with_old_transport_name(self):
        one = self.prepare("a", tools=True)
        two = self.prepare("b", tools=True)
        self.choose_gpt()
        # Both upstream calls must be in flight before either can finish.
        self.ready = threading.Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as workers:
            replies = list(workers.map(self.transport, (one, two)))
        self.assertEqual(len({reply["request_sha"] for reply in replies}), 2)
        for reply in replies:
            self.assertIn("reply", reply)
        self.assertEqual(self.destinations(), [("api.openai.com", "/v1/responses", self.gpt)] * 2)

    def test_late_quota_after_new_answers_cannot_override_selection_or_replay(self):
        sent, release = threading.Event(), threading.Event()

        def wait_for_old_quota(host, port):
            self.assertEqual(host, "api.deepseek.com")
            endpoint = self.connect(host, port)

            def respond():
                sent.set()
                self.assertTrue(release.wait(timeout=10))
                return endpoint

            endpoint.getresponse = respond
            return endpoint

        # All payloads predate the switch. Leave the old request in flight
        # until both a new chat and a reconnected tool turn have succeeded.
        old = self.reopen(wait_for_old_quota)
        first, chat = self.prepare("first"), self.prepare("second")
        child, follow = self.prepare("other topic", tools=True), self.prepare("next")
        with ThreadPoolExecutor(max_workers=3) as workers:
            pending = workers.submit(old, first)
            try:
                self.assertTrue(sent.wait(timeout=5))
                self.choose_gpt()
                self.ready = threading.Barrier(2)
                plain = workers.submit(self.transport, chat)
                tool = workers.submit(self.reopen(), child)
                self.assertIn("reply", plain.result(timeout=8))
                self.assertIn("reply", tool.result(timeout=8))
                self.assertFalse(pending.done())
            finally:
                release.set()
                self.ready = None
            self.assertEqual(pending.result(timeout=5)["failure"], "insufficient_quota")

        self.assertIn("reply", self.reopen()(follow))
        routes = self.destinations()
        self.assertEqual(len(routes), 4)
        self.assertEqual(routes[0], ("api.deepseek.com", ROUTE, self.base))
        self.assertCountEqual(routes[1:3], [
            ("api.openai.com", "/v1/chat/completions", self.gpt),
            ("api.openai.com", "/v1/responses", self.gpt)])
        self.assertEqual(routes[-1], ("api.openai.com", "/v1/chat/completions", self.gpt))


class ResponseTools(unittest.TestCase):
    def setUp(self):
        self.service = _Endpoint()
        self.config = ProxyConfig("https://fixture.invalid" + ROUTE, "fixture", 900, allowed_tools=("pa_skills",))
        self.host = "api.openai.com"
        self.model = "gpt-6.2-sol"
        self.key = "only-an-invented-example"
        selection = SimpleNamespace(selected=lambda: (self.host, ROUTE, self.model, self.key))
        self.vault = CredentialTransport(self.config, "base-secret-example", self.service.connect, directory=selection)
        self.messages = [{"role": "user", "content": "count available skills"}]
        self.action = dict(type="function_call", call_id="call_123", name="pa_skills",
                           arguments='{"name":"*"}', status="completed")
        self.reasoning = dict(type="reasoning", summary=["private"], encrypted_content="opaque-only")
        self.answer = dict(type="message", role="assistant", content=[dict(type="output_text", text="39")])

    def send(self, output, *, stream=False, status="completed", **kwargs):
        response = dict(output=output, status=status, usage={"input_tokens": 10, "output_tokens": 2},
                        private="omit", **kwargs)
        self.service.payload = json.dumps(response).encode()
        body = dict(model="fixture", messages=self.messages, tools=schemas(["pa_skills"]), stream=stream,
                    temperature=0.1, max_tokens=80)
        if stream:
            body["stream_options"] = {"include_usage": True}
        packet = _validated_body(body, "fixture", allowed_tools=("pa_skills",))
        result = self.vault({"completion":base64.b64encode(packet).decode()})
        self.assertEqual(result["request_sha"], hashlib.sha256(packet).hexdigest())
        data = base64.b64decode(result["reply"])
        for v in (b"opaque-only", b"private", b"omit"):
            self.assertNotIn(v, data)
        check_output(lambda *_: "allow", data, stream, True)
        return data

    def test_only_managed_openai_tools_and_stateless_route(self):
        self.send([self.answer])
        method, path, body = self.service.calls[-1]
        self.assertEqual((method, path), ("POST", "/v1/responses"))
        self.assertEqual(body["model"], "gpt-6.2-sol")
        self.assertIs(body["store"], False)
        self.assertEqual(body["max_output_tokens"], 80)
        self.assertEqual(body["input"], self.messages)
        self.assertEqual([t["name"] for t in body["tools"]], ["pa_skills"])
        self.assertFalse({"temperature", "thinking", "previous_response_id", "conversation"} & body.keys())
        for self.host, self.model in [("other.invalid", "gpt-6.2-sol"), ("api.openai.com", "gpt-4.1")]:
            self.service.payload = b'{"choices":[]}'
            packet = _validated_body(dict(model="fixture", messages=self.messages, tools=schemas(["pa_skills"])),
                                     "fixture", allowed_tools=("pa_skills",))
            self.vault({"completion": base64.b64encode(packet).decode()})
            self.assertEqual(self.service.calls[-1][1], ROUTE)

    def test_tool_result_continuity_and_scoping(self):
        reply = json.loads(self.send([self.reasoning, self.action]))
        choice = reply["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        self.messages += [choice["message"], dict(role="tool", tool_call_id="call_123", content="synthetic")]
        result = json.loads(self.send([self.answer]))
        items = self.service.calls[-1][2]["input"]
        self.assertEqual([i.get("type") for i in items[1:]], ["reasoning", "function_call", "function_call_output"])
        self.assertEqual(items[1]["encrypted_content"], "opaque-only")
        self.assertEqual(items[2]["call_id"], items[3]["call_id"])
        self.assertEqual(result["choices"][0]["message"]["content"], "39")
        self.assertEqual(result["usage"]["total_tokens"], 12)
        self.messages[0]["content"] += " changed"
        self.send([self.answer])
        self.assertNotIn("opaque-only", str(self.service.calls[-1][2]))
        self.messages[0]["content"] = "count available skills"
        self.key = "rotated-fixture"
        self.send([self.answer])
        self.assertNotIn("opaque-only", str(self.service.calls[-1][2]))

    def test_sse_frames_pass_existing_content_review(self):
        for output, finish in [([self.answer], "stop"), ([self.reasoning, self.action], "tool_calls")]:
            events = self.send(output, stream=True).strip().split(b"\n\n")
            self.assertEqual(events[-1], b"data: [DONE]")
            self.assertEqual(json.loads(events[1][6:])["choices"][0]["finish_reason"], finish)
            self.assertEqual(json.loads(events[2][6:])["usage"]["total_tokens"], 12)

    def test_fail_closed_on_foreign_duplicate_partial_and_invalid_calls(self):
        with self.assertLogs("security.inference_vault", level="WARNING"):
            for out in [[self.action, self.action], [dict(self.action, name="pa_workspace")],
                        [dict(self.action, arguments="{}")], [dict(self.action, status="in_progress")],
                        [dict(type="web_search_call")], [self.reasoning]]:
                with self.assertRaises(SecurityError) as err:
                    self.send(out)
                self.assertEqual(err.exception.status, 403)
            with self.assertRaises(SecurityError):
                self.send([self.action], status="incomplete", incomplete_details={"reason": "max_output_tokens"})
        data = self.send([self.answer], status="incomplete", incomplete_details={"reason":"max_output_tokens"})
        self.assertEqual(json.loads(data)["choices"][0]["finish_reason"], "length")
