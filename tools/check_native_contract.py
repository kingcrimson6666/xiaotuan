"""Release gate. Run with the target Hermes tree and its dependencies on sys.path.

Build frames with the real adapters and synthetic inputs. Use an ephemeral
test identity for signed controls. Never connect to a running gateway.
"""
import asyncio
from pathlib import Path
import sqlite3
import sys
from unittest.mock import AsyncMock, Mock


async def product_create():
    """Capture the background worker's actual create request without a live DB."""
    from hermes_backend import HermesBackend

    rpc = Mock(call=AsyncMock(return_value={"session_id": "fixture"}))
    adapter = Mock(tool_accounts={"demo"}, _binding=Mock(return_value=None),
                   _capabilities=AsyncMock(), _db=lambda: sqlite3.connect(":memory:"))
    await HermesBackend._logical(adapter, rpc, "demo", "child")
    rpc.call.assert_awaited_once()
    if rpc.call.await_args.args != ("session.create",):
        raise ValueError("worker did not create a child session")
    return dict(method="session.create", params=rpc.call.await_args.kwargs)


def controlled_frames():
    from gateway.session_control_actions import _validate
    from security.native_control import ACTIONS, ControlDenied
    from test_native_owner import Identity
    from test_native_protocol import wire

    owner = Identity()

    def confirm(method, **params):
        if wire(method, **params) is not None:
            raise ValueError("a sensitive control took the ordinary chat path")
        request = dict(method=method, id=7, params=params)
        try:
            owner.proof.verify(owner.sign(request, False, kind="rpc"), "desktop")
        except ControlDenied:
            pass
        else:
            raise ValueError("missing control confirmation")
        kind, frame = owner.proof.verify(owner.sign(request, True, kind="rpc"), "desktop")
        if kind != "rpc" or frame != request:
            raise ValueError("confirmed operation differs from the request")
        return frame

    # The six card actions use the owner's handler instead of the canonical
    # method registry. Validate the payload without invoking its executor.
    cases = {"subgoal.add": {"text": "demo"}, "subgoal.remove": {"index": 1},
             "subgoal.clear": {}, "heartbeat.pause": {}, "heartbeat.resume": {},
             "heartbeat.clear": {}}
    if set(cases) != set(ACTIONS["session_controls"]):
        raise ValueError("the signed action list has changed")
    for action, args in cases.items():
        frame = confirm("session.control", session_id="fixture", profile="default",
                        action=action, args=args)
        _validate(frame["params"]["action"], frame["params"]["args"])
    print("signed controls accepted by the owner validator:", len(cases))
    return confirm("session.interrupt", session_id="fixture", execution_generation=1)


def check():
    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(root), str(root / "tests")]
    from test_native_protocol import wire, workspace_create
    from tui_gateway.contracts.registry import CANONICAL_METHODS, canonical_param_problems
    worker = asyncio.run(product_create())
    samples = [
        wire("session.create", request_id="desktop", profile="default", source="gui"),
        asyncio.run(workspace_create()),
        worker,
        controlled_frames(),
        wire("session.resume", session_id="s", defer_history=True, omit_messages=False),
        wire("session.list", limit=5, scope="stored", cursor="p2"),
        wire("session.transcript", session_id="s", order="latest", limit=10, cursor="p2"),
        wire("session.events.since", session_id="s", replay_epoch="epoch", last_sequence=1),
        wire("prompt.submit", session_id="s", text="offline", submission_id="s1"),
        wire("prompt.submit", session_id="s", text="offline", submission_id="s2",
             queued=True, interrupted=False, voice_turn=True, voice_context="sample", surface="hud"),
    ]
    for frame in samples:
        method, params = frame["method"], frame["params"]
        contract = CANONICAL_METHODS[method]
        problems = canonical_param_problems(contract, params)
        if problems:
            raise ValueError((method, problems))
        contract.params.model_validate(params)
        if method == "session.create":
            expected_source = "cli" if frame is worker else "gui"
            if params.get("source") != expected_source or params.get("toolsets") != ["pa_safe"]:
                raise ValueError("unexpected session create policy")
            legacy = dict(params, source="desktop")
            if "source" not in canonical_param_problems(contract, legacy):
                raise ValueError("Hermes now accepts legacy sources, review the compatibility rule")
    print("canonical native frames accepted:", len(samples))


if __name__ == "__main__":
    check()
