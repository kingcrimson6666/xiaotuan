"""Cloud relay must never present a context summary as a native chat answer."""
from importlib.util import find_spec
import json
import unittest

from security.native_display import ResumeProjection, visible_page
from security.native_relay import NativeGrants, PROTOCOL, TICKET_PROTOCOL, native_application


MARKER = "--- END OF CONTEXT SUMMARY — respond to the message below, not the summary above ---"
SECRET = "model-only simulated handoff"


def snapshot(sid="read"):
    return dict(session_id=sid, stored_session_id="segment", revision=12, subscription_id="keep",
                messages=[dict(role="user", content="first", archived=True, row_id=1),
                          dict(role="assistant", content="first result", archived=True, row_id=2),
                          dict(role="assistant", content=SECRET + MARKER, row_id=3),
                          dict(role="user", content=SECRET + MARKER + "next", row_id=4,
                               message_uid="u4", api_content=SECRET, display_metadata={"submission_id": "s"}),
                          dict(role="assistant", content="last result", row_id=5),
                          dict(role="tool", content="tool data", tool_call_id="tool-1")], message_count=6)


def pages():
    return [
        dict(session_id="read", next_cursor={"v": 1}, rows=[
            dict(row_id=1, row_kind="message", role="user", text="first"),
            dict(row_id=2, row_kind="message", role="assistant", text="first result"),
            dict(row_id=3, row_kind="compaction", role="system", text=SECRET),
            dict(row_id=4, row_kind="compaction", role="system", text=SECRET)]),
        dict(session_id="read", next_cursor={"v": 2}, rows=[
            dict(row_id=4, row_kind="message", role="user", text="next"),
            dict(row_id=5, row_kind="message", role="assistant", text="last result")]),
        dict(session_id="read", rows=[]),
    ]


class DisplayContract(unittest.TestCase):
    def test_long_resume_keeps_exact_order_across_compaction_boundaries(self):
        # Put a model-only record in the last slot of a page. Its visible
        # text then arrives at the start of the following page.
        originals, rows, messages = [], [], []
        for i in range(1, 1201):
            role = "user" if i % 2 else "assistant"
            message = dict(row_id=i, role=role, content=f"visible {i}", message_uid=f"u{i}")
            originals.append(message)
            if i in (100, 399, 998):
                rows.append(dict(row_id=i, row_kind="compaction", role="system", text=SECRET))
                messages.append(dict(message, content=SECRET + MARKER + message["content"],
                                     _compressed_summary=True, api_content=SECRET))
            else:
                messages.append(message.copy())
            rows.append(dict(row_id=i, row_kind="message", role=role, text=message["content"]))
        projection = ResumeProjection.begin("long", dict(session_id="long", messages=messages))
        call = projection.request()
        for offset in range(0, len(rows), 100):
            self.assertEqual(call["params"].get("cursor"), str(offset) if offset else None)
            call = projection.accept(dict(session_id="long", reset=not offset,
                                          rows=rows[offset:offset+100], next_cursor=str(offset+100)))
        self.assertIsNone(projection.accept(dict(session_id="long", rows=[])))
        result = projection.finish()
        self.assertEqual(result["message_count"], len(originals))
        self.assertEqual(result["messages"], originals)
        self.assertNotIn(SECRET, json.dumps(result))

    def test_normal_resume_needs_no_extra_call(self):
        self.assertIsNone(ResumeProjection.begin("s", dict(session_id="s", messages=[dict(content="ok")])))
        self.assertIsNone(ResumeProjection.begin("s", dict(session_id="s", message_count=12)))

    def test_carrier_split_across_pages_preserves_identity_and_tools(self):
        raw = snapshot()
        projection = ResumeProjection.begin("segment", raw)
        self.assertEqual(projection.request()["params"], dict(session_id="read", order="oldest", limit=100))
        for index, page in enumerate(pages()):
            request = projection.accept(page)
            if index < 2:
                self.assertEqual(request["params"]["cursor"], page["next_cursor"])
            else:
                self.assertIsNone(request)
        fixed = projection.finish()
        self.assertNotIn(SECRET, json.dumps(fixed))
        self.assertEqual(fixed["revision"], 12)
        self.assertEqual(fixed["subscription_id"], "keep")
        self.assertEqual(fixed["message_count"], 5)
        self.assertEqual([m["content"] for m in fixed["messages"]],
                         ["first", "first result", "next", "last result", "tool data"])
        self.assertEqual(fixed["messages"][2]["message_uid"], "u4")
        self.assertEqual(fixed["messages"][2]["row_id"], 4)
        self.assertEqual(fixed["messages"][-1]["tool_call_id"], "tool-1")
        self.assertEqual(raw["message_count"], 6)

    def test_user_can_literally_quote_a_summary_delimiter(self):
        original = dict(session_id="s", messages=[dict(row_id=1, role="user", content=MARKER)], message_count=1)
        stream = ResumeProjection.begin("s", original)
        stream.accept(dict(session_id="s", rows=[dict(row_id=1, role="user", text=MARKER)], next_cursor="a"))
        stream.accept(dict(session_id="s", rows=[]))
        self.assertEqual(stream.finish(), original)

    def test_ambiguous_stale_or_mismatched_pages_cannot_return_the_raw_snapshot(self):
        with self.assertRaises(ValueError):
            ResumeProjection.begin("other", snapshot())
        page, tail, end = pages()
        for bad in [dict(page, session_id="other"), dict(page, next_cursor=None),
                    dict(page, rows=[42])]:
            with self.assertRaises(ValueError):
                ResumeProjection.begin("read", snapshot()).accept(bad)
        stream = ResumeProjection.begin("read", snapshot())
        stream.accept(page)
        with self.assertRaises(ValueError):
            stream.accept(page)
        with self.assertRaises(ValueError):
            stream.accept(dict(tail, reset=True))
        with self.assertRaises(ValueError):
            ResumeProjection.begin("read", snapshot()).finish()
        for invalid in [dict(truncated=True), dict(role="assistant"), dict(text="")]:
            stream = ResumeProjection.begin("read", snapshot())
            stream.accept(page)
            stream.accept(dict(tail, rows=[dict(tail["rows"][0], **invalid)]))
            stream.accept(end)
            with self.assertRaises(ValueError):
                stream.finish()

    def test_native_reset_on_first_cursorless_page_is_not_a_mid_stream_reset(self):
        first, second, end = pages()
        session = ResumeProjection.begin("read", snapshot())
        session.accept(dict(first, reset=True))
        session.accept(dict(second, reset=False))
        session.accept(dict(end, reset=False))
        self.assertNotIn(SECRET, json.dumps(session.finish()))

    def test_direct_history_still_paginates_without_model_only_rows(self):
        page = pages()[0]
        delivered = visible_page(page)
        self.assertEqual(delivered["next_cursor"], page["next_cursor"])
        self.assertEqual(len(delivered["rows"]), 2)
        self.assertNotIn(SECRET, json.dumps(delivered))


@unittest.skipUnless(find_spec("aiohttp"), "native relay runtime is required")
class RelayIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_page_projection_keeps_events_request_ids_and_all_original_permissions(self):
        from aiohttp import ClientSession, web
        from aiohttp.test_utils import TestServer
        calls = []

        async def gateway(request):
            ws = web.WebSocketResponse(protocols=[PROTOCOL])
            await ws.prepare(request)
            async for message in ws:
                frame = message.json()
                calls.append(frame)
                params = frame["params"]
                method = frame["method"]
                if method == "session.resume":
                    data = snapshot(params["session_id"])
                    await ws.send_json(dict(jsonrpc="2.0", method="event", params={"event": "tick"}))
                elif method == "session.transcript":
                    page = params.get("cursor", {"v": 0})["v"]
                    data = dict(pages()[page], reset=page == 0)
                else:
                    data = dict(ready=True)
                await ws.send_json(dict(jsonrpc="2.0", id=frame["id"], result=data))
            return ws

        app = web.Application()
        app.router.add_get("/api/ws", gateway)
        async with TestServer(app) as owner:
            grants = NativeGrants(lambda a, d: (a, d) == ("a", "desk"))
            relay = native_application(str(owner.make_url("/")).rstrip("/"), grants)
            async with TestServer(relay) as server, ClientSession() as client:
                key = grants.issue("a", "desk")
                async with client.ws_connect(server.make_url("/api/ws"), protocols=[PROTOCOL, TICKET_PROTOCOL + key]) as ws:
                    async def ask(rid, method, **args):
                        await ws.send_json(dict(jsonrpc="2.0", id=rid, method=method,
                                                params=dict(session_id="read", **args)))
                    await ask(14, "session.resume", omit_messages=False)
                    await ask("request-15", "session.status")
                    replies = [await ws.receive_json(timeout=3) for _ in range(3)]
                    self.assertNotIn(SECRET, json.dumps(replies))
                    event, = [msg for msg in replies if "method" in msg]
                    self.assertEqual(event["params"]["event"], "tick")
                    response = {m["id"]: m for m in replies if "id" in m}
                    self.assertTrue(response["request-15"]["result"]["ready"])
                    self.assertEqual(response[14]["result"]["message_count"], 5)
                    self.assertEqual(response[14]["result"]["messages"][2]["content"], "next")
                    await ask(16, "session.transcript", cursor={"v": 2})
                    self.assertEqual(len((await ws.receive_json(timeout=3))["result"]["rows"]), 2)
                    self.assertNotIn("cursor", calls[-1]["params"])
                    self.assertTrue(all(r["params"]["session_id"] == "read" for r in calls))
                    await ask(17, "session.mutate", operation="compress")
                    self.assertIn("error", await ws.receive_json(timeout=3))
                    self.assertFalse(any(r["method"] == "session.mutate" for r in calls))
                    # A response from a changed session must not release the buffered resume.
                    await ws.send_json(dict(jsonrpc="2.0", id=19, method="session.resume", params={"session_id": "other"}))
                    await ws.receive_json(timeout=3)
                    error = await ws.receive_json(timeout=3)
                    self.assertIn("error", error)
                    self.assertNotIn(SECRET, json.dumps(error))
