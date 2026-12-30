"""Check actual relay output, including the signed-workspace branch."""
import json
import unittest
import uuid
from unittest.mock import AsyncMock, Mock

from security import native_control as control
from security.native_relay import NativeLease, NativeRequestError, permitted_frame
from security.native_workspace import NativeWorkspace


def wire(method, **params):
    return permitted_frame(dict(jsonrpc="2.0", id=4, method=method, params=params), safe_tools=True)


async def workspace_create():
    # The upstream desktop request is already verified. The separate directory
    # grant must still succeed before a workspace can be passed to Hermes.
    access = Mock()
    access.local.project = AsyncMock()
    create = dict(method="session.create", id=3, params=dict(
        request_id=str(uuid.uuid4()), cwd="/workspace", profile="default", source="gui"))
    lease = NativeLease("test", "desktop", lambda a, d: True)
    channel = control.OwnerChannel(access, lease, None, None, AsyncMock())
    channel.proof = Mock()
    channel.proof.verify.return_value = ("rpc", create)
    frame = dict(jsonrpc="2.0", id="xt-"+str(uuid.uuid4()), method="xt.owner.invoke", params={})
    result = await channel.process(frame)
    access.local.project.assert_awaited_once_with(lease, frame["params"])
    await channel.close()
    return result


class DesktopProtocol(unittest.IsolatedAsyncioTestCase):
    async def test_both_creates_keep_gui_and_server_selected_tools(self):
        one = wire("session.create", request_id="test", profile="default", source="gui",
                   toolsets=["terminal"], model="other", cwd="/outside")
        self.assertEqual(one["params"], dict(request_id="test", source="gui", toolsets=["pa_safe"]))
        two = await workspace_create()
        self.assertEqual(two["params"]["source"], "gui")
        self.assertEqual(two["params"]["toolsets"], ["pa_safe"])
        self.assertTrue(two["params"]["cwd_explicit"])
        self.assertEqual(two["params"]["cwd"], "/workspace")

    def test_submit_keeps_queue_and_voice_but_not_model_or_author_overrides(self):
        submitted = dict(session_id="s", text="test", submission_id="u", queued=True,
                         voice_turn=True, voice_context="fixture", interrupted=False,
                         surface="hud", title_preview="preview")
        actual = wire("prompt.submit", **submitted, api_text="different",
                      turn_author={"name":"other"}, model_override={"model":"other"},
                      expected_sequence=23, unattended=True)
        self.assertEqual(actual["params"], submitted)
        for bad in (dict(queued=1), dict(voice_context={}), dict(interrupted="true"),
                    dict(attachments=[{"path":"unverified", "mime":"image/png"}]),
                    dict(display_kind="hidden")):
            with self.subTest(key=next(iter(bad))), self.assertRaises(NativeRequestError):
                wire("prompt.submit", session_id="s", text="test", **bad)

    def test_history_paging_keeps_opaque_cursor_and_order(self):
        for method, opts in [("session.transcript", dict(session_id="s", order="latest")),
                             ("session.list", dict(scope="stored"))]:
            args = dict(opts, cursor="p2.a-b_0", limit=10)
            self.assertEqual(wire(method, **args, include_hidden=True, inline_images=True)["params"], args)
        for method, args in [("session.list", dict(scope="other")), ("session.list", dict(limit=-1)),
                             ("session.transcript", dict(order="other")),
                             ("session.transcript", dict(cursor="too\nlong"))]:
            with self.subTest(method=method), self.assertRaises(NativeRequestError):
                wire(method, **args)
        self.assertIsNone(wire("session.interrupt", session_id="s", execution_generation=1))
        self.assertIn("session.interrupt", control.ACTIONS["rpc_confirm"])
        self.assertIsNone(wire("approval.respond", session_id="s"))

    async def test_profile_by_name_reads_default_only(self):
        default = dict(name="default", display_name="test", is_default=True)
        other = dict(name="other", display_name="different")
        async def read(status, data):
            upstream = AsyncMock(return_value=(status, data))
            result = await NativeWorkspace({})("GET", "profiles/default", {}, None,
                                                   None, upstream, proof=None)
            upstream.assert_awaited_once_with("GET", "profiles", {"profile":"default"}, None)
            return result
        status, selected = await read(200, dict(profiles=[other, dict(default, path="/internal")]))
        self.assertEqual((status, selected), (200, default))
        self.assertEqual((await read(200, dict(profiles=[other])))[0], 404)
        self.assertEqual((await read(200, {}))[0], 502)
        self.assertEqual((await read(503, {}))[0], 503)
        self.assertNotIn("/internal", json.dumps(selected))
