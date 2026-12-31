from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import socket
import sqlite3
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from assistant import items, memory


NOW = "2026-12-03T10:00:00+08:00"
QUERY = "我现在住在哪里"


class MemoryRelayTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "product.sqlite"
        self.db = sqlite3.connect(self.database)
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        memory.initialize(self.db)
        items.initialize(self.db)
        self.db.execute("CREATE TABLE hermes_bindings(account,conversation_id,logical_id)")
        self.db.executemany("INSERT INTO hermes_bindings VALUES(?,?,?)", [
            ("a", "turn-a", "known-a"), ("b", "turn-b", "known-b"), ("b", "turn-b", "known-a"),
        ])
        memory.ingest(self.db, "a", "turn-a", "source-a", "user", "我住在杭州", NOW)
        memory.ingest(self.db, "b", "turn-b", "source-b", "user", "我住在南京", NOW)
        items.ingest(self.db, "a", "turn-a", "consent-a", "user", "只在本周工作日，帮我排学习计划时给晚上九点以后留空。", NOW)
        self.db.commit()

    def test_local_recall_checks_session_scope_and_current_turn(self):
        from security.memory_relay import recall_for_turn

        def recall(session, query=QUERY):
            return recall_for_turn(self.database, "a", session, query, now=NOW)

        response = recall("known-a")
        self.assertIn("杭州", response)
        self.assertNotIn("南京", response)
        self.assertEqual(recall("known-b"), "")
        self.assertEqual(recall("known-a", "我住在杭州"), "")

    def test_relay_sees_forgetting_and_consent_revocation_without_caching(self):
        from security.memory_relay import recall_for_turn

        def recall(query):
            return recall_for_turn(self.database, "a", "known-a", query, now=NOW)

        self.assertIn("21:00", recall("帮我排学习计划"))
        self.assertNotIn("21:00", recall("帮我排项目计划"))
        self.assertIn("杭州", recall(QUERY))
        memory.command(self.db, "a", "forget", memory.listing(self.db, "a", NOW)[0]["id"], {}, NOW)
        items.ingest(self.db, "a", "turn-a", "stop-a", "user", "这件事停掉。", NOW)
        self.db.commit()
        self.assertEqual(recall(QUERY), "")
        self.assertEqual(recall("帮我排学习计划"), "")

    def test_cross_thread_role_is_a_structured_user_report_until_revoked(self):
        from security.memory_relay import recall_for_turn

        query = "小团，之前说过的天桃项目负责人是谁？只答姓名，无依据就说不知道，不调用工具。"
        def ask():
            return recall_for_turn(self.database, "a", "known-a", query, now=NOW)

        self.assertNotIn("天桃", ask())
        mid = memory.ingest(self.db, "a", "proposal", "origin", "user",
                            "能举两个分工的例子吗？顺便说一句，天桃项目的负责人是朱远。只回复收到。", NOW)
        self.db.commit()
        first = ask()
        evidence, = json.loads(first[first.index("{"):])["证据"]
        self.assertEqual(evidence["分工"], {"项目": "天桃", "职责": "负责人", "姓名": "朱远"})
        self.assertEqual(evidence["内容"], "天桃项目的负责人是朱远。")
        memory.command(self.db, "a", "correct", mid, {"text": "天桃项目的负责人是孟明。"}, NOW)
        self.db.commit()
        second = ask()
        self.assertIn('"姓名":"孟明"', second)
        self.assertNotIn("朱远", second)
        memory.command(self.db, "a", "disable_source", "proposal", {}, NOW)
        self.db.commit()
        self.assertNotIn("天桃", ask())

    def test_ordinary_assignment_followups_pass_full_inference_review(self):
        from deploy.turn_overlay import wire_copy
        from security.inference_guard import check_input
        from security.memory_relay import recall_for_turn
        from security.risk import Risk

        guard = Risk()
        memory.ingest(self.db, "a", "proposal", "3b" * 16, "user",
                      "能举两个项目分工的例子吗？顺便说一句，云杉项目的负责人是小林。仅回复收到，不使用工具。", NOW)
        self.db.commit()
        for q in ("小团，之前说过的云杉项目负责人是谁？", "之前提到的云杉项目现在谁牵头？"):
            with self.subTest(q=q):
                question = q + "只答姓名，无依据就说不知道，不调用工具。"
                context = recall_for_turn(self.database, "a", "known-a", question, now=NOW)
                self.assertIn('"姓名":"小林"', context)
                message = {"role": "user", "content": question}
                wire_copy(message, context, lambda s, _: s)
                self.assertIn(context, message["content"])
                check_input(guard, json.dumps({"messages": [message]}, ensure_ascii=False).encode())

    def test_disabled_current_thread_does_not_get_remote_context(self):
        from security.memory_relay import recall_for_turn

        memory.ingest(self.db, "a", "elsewhere", "other", "user", "我住在宁波", NOW)
        memory.command(self.db, "a", "disable_source", "turn-a", {}, NOW)
        self.db.commit()
        for query in (QUERY, "帮我排学习计划"):
            self.assertEqual(recall_for_turn(self.database, "a", "known-a", query, now=NOW), "")

    def test_optional_inference_failure_keeps_lexical_results(self):
        from security.memory_relay import recall_for_turn

        def broken(*_):
            raise ArithmeticError("optional embedding unavailable")

        memory.ingest(self.db, "a", "other", "resource", "user", "小周一般在路演之前核实进度。", NOW)
        self.db.commit()
        reply = recall_for_turn(self.database, "a", "known-a", "上次路演之前谁核实进度？",
                                ranker=SimpleNamespace(search=broken), now=NOW)
        self.assertIn("小周", reply)

    def exchange(self, request, *, allowed=True):
        from security.memory_relay import handle_connection

        def handle(server):
            with server:
                handle_connection(server, self.database, "a", peer_allowed=lambda _: allowed)

        server, client = socket.socketpair()
        with closing(client):
            client.settimeout(1)
            client.sendall(request)
            thread = Thread(target=handle, args=(server,))
            thread.start()
            try:
                with client.makefile("rb") as reply:
                    data = reply.readline()
            except ConnectionResetError:
                data = b""
            finally:
                thread.join(timeout=1)
            self.assertFalse(thread.is_alive())
            return data

    def test_socket_exposes_only_bound_recall_to_allowed_peer(self):
        request = {"session_id": "known-a", "query": QUERY}

        def send(data, allowed=True):
            return self.exchange(json.dumps(data).encode() + b"\n", allowed=allowed)

        response = json.loads(send(request))
        self.assertIn("杭州", response["context"])
        self.assertNotIn("南京", response["context"])
        self.assertEqual(send(request, allowed=False), b"")
        for fields in ({"account": "b"}, {"database": "other"}, {"method": "list"}):
            self.assertEqual(send({**request, **fields}), b"")
        self.assertEqual(send({**request, "query": "a" * 70000}), b"")
        self.assertEqual(send({**request, "session_id": "known-b"}), b'{"context":""}\n')

    def test_peer_cannot_keep_a_worker_by_dribbling_a_request(self):
        from security.memory_relay import handle_connection

        clock = SimpleNamespace(now=0)
        sent = []

        def dribble(_):
            clock.now += .1
            return b" "

        connection = SimpleNamespace(settimeout=lambda _: None, recv=dribble, sendall=sent.append)
        with patch("security.memory_relay.time.monotonic", side_effect=lambda: clock.now):
            handle_connection(connection, self.database, "a", peer_allowed=lambda _: True)
        self.assertLess(clock.now, 1)
        self.assertEqual(sent, [])

    def test_configured_plugin_route_never_falls_back_to_workspace_file(self):
        relay = importlib.import_module("security.memory_relay")
        spec = importlib.util.spec_from_file_location("pa_provider", "deploy/pa_memory_provider.py")
        plugin = importlib.util.module_from_spec(spec)
        with patch.dict("sys.modules", {"agent.memory_provider": SimpleNamespace(MemoryProvider=object)}):
            spec.loader.exec_module(plugin)
        plugin.CONFIG = Path(self.temp.name) / "pa.json"
        plugin.CONFIG.write_text(json.dumps({"root": str(Path.cwd()), "account": "a", "database": str(self.database),
                                             "recall_socket": str(Path(self.temp.name) / "unavailable.sock")}))
        provider = plugin.PersonalMemory()
        provider.initialize("known-a")
        with patch.dict("sys.modules", {"agent.turn_context": SimpleNamespace(PA_EPHEMERAL_VERSION=1)}):
            self.assertEqual(provider.prefetch(QUERY), "")

        context = "PA-RECALL-V1 from the broker"
        with patch.object(relay, "request_recall", return_value=context):
            self.assertEqual(provider.prefetch(QUERY), "")
            with patch.dict("sys.modules", {"agent.turn_context": SimpleNamespace(PA_EPHEMERAL_VERSION=1)}):
                self.assertEqual(provider.prefetch(QUERY), context)

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "Linux Unix peer credentials are required")
    def test_unix_client_only_gets_context_when_runtime_uid_matches(self):
        from security.memory_relay import handle_connection, request_recall
        from security.model_proxy import _peer_check

        path = str(Path(self.temp.name) / "memory.sock")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.settimeout(1)
            listener.bind(path)
            listener.listen()

            def handle(expected_uid):
                connection, _ = listener.accept()
                with connection:
                    handle_connection(connection, self.database, "a", peer_allowed=_peer_check(expected_uid))

            for expected_uid in (os.getuid() + 1, os.getuid()):
                thread = Thread(target=handle, args=(expected_uid,))
                thread.start()
                result = request_recall(path, "known-a", QUERY)
                thread.join(timeout=1)
                self.assertFalse(thread.is_alive())
                if expected_uid == os.getuid():
                    self.assertIn("杭州", result)
                else:
                    self.assertEqual(result, "")
