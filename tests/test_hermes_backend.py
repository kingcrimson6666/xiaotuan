import unittest
import tempfile
import json
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch


class BackendContract(unittest.TestCase):
    def test_terminal_output_is_bound_to_admission(self):
        from hermes_backend import completed
        events = [{"type":"message.complete","payload":{"admission_id":"old","status":"complete","text":"old"}},
                  {"type":"message.complete","payload":{"admission_id":"new","status":"complete","text":"new"}}]
        self.assertEqual(completed(events, "new"), "new")
        self.assertIsNone(completed(events,"missing"))

    def test_failure_never_appears_as_answer(self):
        from hermes_backend import completed
        with self.assertRaises(RuntimeError):
            completed([{"type":"message.complete","payload":{"admission_id":"x",
                        "status":"error","text":"provider unavailable"}}],"x")


class GatewayFixture:
    def __init__(self):
        self.submissions = []
        self.lose_ack = False
        self.notifications = []
        self.calls = []

    async def call(self, method, **params):
        self.calls.append((method, params))
        if method == "runtime.describe":
            return {"capabilities": ["session-transcript-v1"]}
        if method in ("session.create", "session.resume"):
            return {"session_id": "sid", "last_sequence": 4, "replay_epoch": "epoch"}
        if method == "prompt.submit":
            self.submissions.append(params)
            if self.lose_ack:
                raise ConnectionError("lost ACK")
            return {"admission_id": "admit", "status": "queued", "ref": {"session_id": "sid"}}
        if method == "session.events.since":
            return {"events": [
                {"session_id": "sid", "type": "message.complete", "payload": {
                    "admission_id": "other", "status": "complete", "text": "other"}},
                {"session_id": "sid", "type": "message.complete", "payload": {
                    "admission_id": "admit", "status": "complete", "text": "hello",
                    "persisted_turn": {"submission_id": "sub"}}}]}
        if method == "session.transcript":
            return {"session_id": "sid", "rows": [{"row_id": 14, "row_kind": "message", "role": "user",
                    "timestamp": 1704067200, "text": "hello", "submission_id": "sub"}],
                    "reset": False, "next_cursor": "opaque"}
        raise AssertionError(method)

    @asynccontextmanager
    async def connect(self, account):
        yield self


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        from hermes_backend import HermesBackend
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = {"database": str(Path(self.tmp.name) / "pa.sqlite"), "hermes_bin": "hermes",
                       "accounts": {"owner": {"hermes_home": self.tmp.name, "token": "test-only"}}}
        self.backend = HermesBackend(self.config)
        self.gateway = GatewayFixture()
        self.backend._connect = self.gateway.connect

    def test_success_is_persisted_and_never_resubmitted_on_restart(self):
        from hermes_backend import HermesBackend
        self.assertEqual(self.backend.run("owner", "conv", "sub", "hi"), "hello")
        restored = HermesBackend(self.config)
        self.assertEqual(restored.recover("owner", "conv", "sub", "hi"), "hello")
        self.assertEqual(len(self.gateway.submissions), 1)

    def test_lost_receipt_reconciles_using_submission_bound_terminal(self):
        self.gateway.lose_ack = True
        with self.assertRaises(Exception) as caught:
            self.backend.run("owner", "conv", "sub", "hi")
        self.assertTrue(getattr(caught.exception, "unknown", False))
        self.assertEqual(self.backend.recover("owner", "conv", "sub", "hi"), "hello")
        self.assertEqual(len(self.gateway.submissions), 1)

    def test_history_does_not_create_sessions_and_returns_opaque_cursor(self):
        self.assertEqual(self.backend.history("owner", "new")["rows"], [])
        self.assertFalse(self.gateway.calls)
        self.backend.run("owner", "conv", "sub", "hi")
        page = self.backend.history("owner", "conv", "oldcursor")
        self.assertTrue(page["has_more"])
        self.assertEqual((page["cursor"], page["rows"][0]["row_id"]), ("opaque", "14"))
        self.assertEqual(page["rows"][0]["timestamp"], "2024-01-01T00:00:00+00:00")
        self.assertEqual(self.gateway.calls[-1][1]["cursor"], "oldcursor")

    def test_runtime_capabilities_are_verified_before_use(self):
        capabilities = self.backend.describe("owner")
        self.assertIn("session-transcript-v1", capabilities["capabilities"])
        self.assertFalse(self.gateway.submissions)

    def test_local_ticket_never_goes_in_the_url_or_another_accounts_environment(self):
        from types import SimpleNamespace
        from hermes_backend import HermesBackend
        backend = HermesBackend(self.config)
        def attach(cmd, env, capture_output, timeout):
            self.assertEqual(env["HERMES_HOME"], self.tmp.name)
            self.assertNotIn("test-only", cmd)
            return SimpleNamespace(returncode=0, stdout=json.dumps({
                "url": "ws://127.0.0.1:9999/api/ws", "protocol": "hermes-gateway-v1",
                "ticket": "mock-ticket"}).encode())
        with patch.dict("sys.modules", {"hermes_cli.gateway_runtime_attach": None}), patch("subprocess.run", attach):
            url, protocols = backend._attach("owner")
        self.assertNotIn("mock-ticket", url)
        self.assertEqual(protocols[-1], "hermes-gateway-ticket.mock-ticket")

    def test_gateway_attach_uses_fresh_profile_scoped_tickets_without_spawning_cli(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        home = Path(self.tmp.name).resolve()
        endpoint = SimpleNamespace(profile_id=str(home), api_origin="http://127.0.0.1:9999")
        attach = Mock(side_effect=[SimpleNamespace(receipt=SimpleNamespace(endpoint=endpoint), ticket=t)
                                  for t in ("first", "second", "third")])
        module = SimpleNamespace(attach_gateway=attach)
        with patch.dict("sys.modules", {"hermes_cli.gateway_runtime_attach": module}), \
             patch("subprocess.run", side_effect=AssertionError("unexpected gateway CLI")):
            for ticket in ("first", "second"):
                url, protocols = self.backend._attach("owner")
                self.assertEqual(url, "ws://127.0.0.1:9999/api/ws")
                self.assertEqual(protocols, ["hermes-gateway-v1", "hermes-gateway-ticket." + ticket])
                self.assertEqual(attach.call_args.args, (home,))
            endpoint.profile_id = str(home / "another")
            with self.assertRaises(RuntimeError):
                self.backend._attach("owner")

    def test_wire_rpc_keeps_a_terminal_arriving_before_receipt(self):
        from hermes_backend import _Rpc
        class Socket:
            frames = iter([{"method": "event", "params": {"type": "message.complete", "payload": {
                "admission_id": "sub", "status": "complete", "text": "ready"}}},
                           {"jsonrpc": "2.0", "id": 1, "result": {"status": "queued"}}])
            async def send(self, msg):
                pass
            async def recv(self):
                return json.dumps(next(self.frames))
        rpc = _Rpc(Socket())
        receipt = asyncio.run(rpc.call("prompt.submit", session_id="sid", submission_id="sub", text="hi"))
        self.assertEqual(receipt["status"], "queued")
        from hermes_backend import completed
        self.assertEqual(completed(rpc.notifications, "sub"), "ready")

    def test_replay_advances_by_sequence_and_stops_when_new_snapshot_is_required(self):
        before = self.gateway.call
        cursors = []
        async def wire(method, **params):
            if method != "session.events.since":
                return await before(method, **params)
            cursors.append(params["last_sequence"])
            if len(cursors) == 1:
                return {"events": [{"seq": 17, "type": "message.delta", "session_id": "sid", "payload": {}}]}
            if len(cursors) == 2:
                return {"events": [], "snapshot_required": True}
            raise AssertionError("poll repeated an expired replay")
        self.gateway.call = wire
        with self.assertRaises(RuntimeError) as result:
            self.backend.run("owner", "conv", "sub", "hi")
        self.assertTrue(result.exception.unknown)
        self.assertEqual(cursors, [4, 17])
        self.assertEqual(len(self.gateway.submissions), 1)

    def test_proven_terminal_failure_stays_failed_after_a_restart(self):
        from hermes_backend import HermesBackend, TurnFailed
        before = self.gateway.call
        async def wire(method, **params):
            result = await before(method, **params)
            if method == "session.events.since":
                result["events"][1]["payload"]["status"] = "error"
            return result
        self.gateway.call = wire
        with self.assertRaises(TurnFailed):
            self.backend.run("owner", "conv", "sub", "hi")
        with self.assertRaises(TurnFailed) as failed:
            HermesBackend(self.config).recover("owner", "conv", "sub", "hi")
        self.assertIs(getattr(failed.exception, "unknown", None), False)
        self.assertEqual(len(self.gateway.submissions), 1)

    def test_stored_row_aliases_bind_content_to_stable_anchor(self):
        row = self.backend._row({"_row_id": 63, "content": "已发货", "role": "user",
                                 "persisted_turn": {"submission_id": "sub", "admission_id": "admit"}})
        self.assertEqual((row["row_id"], row["text"], row["submission_id"], row["admission_id"]),
                         ("63", "已发货", "sub", "admit"))

    def test_recovery_after_product_claim_before_adapter_proof_sends_original_id_once(self):
        from store import Store
        from engine import Engine
        from hermes_backend import HermesBackend
        ledger = Store(self.config["database"])
        home = ledger.open("owner")["main_id"]
        conversation = ledger.create("owner", "复核")["id"]
        coordinator = Engine(ledger, self.backend, inline_routing=True)
        coordinator.submit("owner", "q", home, "复核两份文件", target_id=conversation)
        claim = coordinator.claim()
        self.assertEqual(self.gateway.submissions, [])

        restarted = HermesBackend(self.config)
        restarted._connect = self.gateway.connect
        recovered = Engine(ledger, restarted, inline_routing=True)
        recovered.execute(claim, recover=True)
        part = ledger.request("owner", "q")["dispatches"][0]
        self.assertEqual(part["status"], "completed")
        self.assertEqual([p["submission_id"] for p in self.gateway.submissions], [claim["id"]])
        self.assertEqual(restarted.recover("owner", conversation, claim["id"], claim["text"]), "hello")
        self.assertEqual(len(self.gateway.submissions), 1)

    def test_recovery_only_sends_current_and_authorized_claim(self):
        from store import Store
        from engine import Engine
        ledger = Store(self.config["database"])
        main = ledger.open("owner")["main_id"]
        child = ledger.create("owner", "准备")["id"]
        engine = Engine(ledger, self.backend, inline_routing=True)
        engine.submit("owner", "x", main, "执行原计划", target_id=child)
        claim = engine.claim()
        self.assertIsNone(self.backend.recover("owner", child, claim["id"], "别的输入"))
        with ledger.tx(True) as db:
            db.execute("UPDATE attempts SET superseded=1 WHERE account=? AND id=?", ("owner", claim["id"]))
        self.assertIsNone(self.backend.recover("owner", child, claim["id"], claim["text"]))
        self.assertIsNone(self.backend.recover("owner", child, "invented", "执行原计划"))
        self.assertEqual(self.gateway.calls, [])

    def test_an_existing_intent_with_no_ack_or_result_is_left_unknown(self):
        from hermes_backend import HermesBackend, Uncertain
        self.gateway.lose_ack = True
        with self.assertRaises(Uncertain):
            self.backend.run("owner", "conv", "sub", "hi")
        original = self.gateway.call
        async def missing(method, **params):
            if method == "session.events.since":
                return {"events": [], "snapshot_required": True}
            return await original(method, **params)
        self.gateway.call = missing
        restarted = HermesBackend(self.config)
        restarted._connect = self.gateway.connect
        self.assertIsNone(restarted.recover("owner", "conv", "sub", "hi"))
        self.assertEqual(len(self.gateway.submissions), 1)

    def test_history_skips_tools_and_compaction_without_hiding_the_next_message(self):
        self.backend.run("owner", "conv", "sub", "hi")
        pages = {
            None: ([{"row_kind": "message", "role": "tool", "tool_call_id": "tc-1",
                     "content": "not user evidence"},
                    {"row_kind": "message", "role": "assistant", "content": None,
                     "tool_calls": [{"id": "tc-2", "type": "function"}]},
                    {"row_kind": "compaction", "role": "system", "content": "summary"}], "middle"),
            "middle": ([{"row_kind": "message", "role": "tool", "tool_call_id": "tc-2", "content": "result"},
                        {"row_kind": "message", "role": "user", "_row_id": 93,
                         "content": "邮件已发送", "timestamp": 1704067200}], "tail"),
            "tail": ([], "tail"),
        }
        async def call(method, **params):
            self.assertEqual(method, "session.transcript")
            items, cursor = pages[params.get("cursor")]
            return {"session_id": "sid", "rows": items, "reset": False, "next_cursor": cursor}
        self.gateway.call = call
        first = self.backend.history("owner", "conv")
        self.assertTrue(first["has_more"])
        self.assertEqual(first["rows"], [])
        second = self.backend.history("owner", "conv", first["cursor"])
        self.assertTrue(second["has_more"])
        self.assertEqual([(r["row_id"], r["text"]) for r in second["rows"]], [("93", "邮件已发送")])
        self.assertFalse(self.backend.history("owner", "conv", second["cursor"])["has_more"])
        pages[None] = ([{"row_kind": "message", "role": "assistant", "text": "没有来源锚点的原文"}], "p2")
        with self.assertRaisesRegex(RuntimeError, "稳定来源"):
            self.backend.history("owner", "conv")

    def test_create_retry_freezes_explicit_empty_toolsets_and_keeps_existing_policy(self):
        original = self.gateway.call
        creations = []
        async def create_ack_lost(method, **params):
            if method == "session.create":
                creations.append(params.copy())
                if len(creations) == 1:
                    raise ConnectionError("creation succeeded but reply was lost")
            return await original(method, **params)
        self.gateway.call = create_ack_lost
        with self.assertRaises(ConnectionError):
            self.backend.run("owner", "conv", "sub", "hi")
        self.assertEqual(self.backend.run("owner", "conv", "sub", "hi"), "hello")
        self.assertEqual(len(creations), 2)
        self.assertEqual(creations[0], creations[1])
        self.assertEqual(creations[0].get("toolsets"), [])
        self.assertEqual(self.backend.run("owner", "conv", "later", "next"), "hello")
        self.assertEqual(len(creations), 2)
