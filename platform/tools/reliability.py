"""Isolated process test. Real HTTP, SSE, TLS, gRPC, Engine and SQLite.

The fake model records attempts and never calls a model provider. Production
configuration is not read, and no public listener is created.
"""
import argparse
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time

import aiohttp

try:
    from asyncio import timeout as deadline
except ImportError:  # Python 3.10 dependency of aiohttp
    from async_timeout import timeout as deadline

BASE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BASE))
os.environ.update(PA_ROUTER_MODEL="", PA_ROUTER_URL="")
from engine import Engine
from server import make_server
from store import Store
from security.mock_mail import MockMail, receipt_database
from security.policy import PENDING_SECONDS
from security.service import SecurityService


def ports(n):
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(n)]
        for s in sockets:
            s.bind(("127.0.0.1", 0))
        return [f"127.0.0.1:{s.getsockname()[1]}" for s in sockets]


def stop(p):
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=6)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(timeout=4)


class Worker:
    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()
        self.parallel = threading.Event()
        self.release = threading.Event()
        self.active = set()
        self.overlap = False

    def run(self, account, cid, aid, text):
        assert account == "synthetic-a"
        with self.lock:
            self.calls.append(aid)
            if cid in self.active:
                self.overlap = True
            self.active.add(cid)
            if len(self.active) == 2:
                self.parallel.set()
        try:
            if not self.release.wait(15):
                raise TimeoutError("blocked workers were not released")
            return "done " + "合成结果" * 90
        finally:
            with self.lock:
                self.active.discard(cid)


class DelayFirstAck(Engine):
    def submit(self, *args, **kwargs):
        result = super().submit(*args, **kwargs)
        if not self.commit.is_set():
            self.commit.set()
            self.reply.wait(15)
        return result


async def scenario(bin_dir, root, stack):
    assert __debug__, "run with assertions enabled"
    account = "synthetic-a"
    store = Store(root / "db.sqlite")
    worker = Worker()
    engine = DelayFirstAck(store, worker)
    engine.commit, engine.reply = threading.Event(), threading.Event()
    engine.start()
    stack.callback(engine.stop)
    stack.callback(worker.release.set)
    stack.callback(engine.reply.set)
    # The same independent device identities must survive every protocol hop.
    clock = [int(time.time())]
    ledger = root / "fixture-authority.sqlite"
    mailbox = receipt_database(ledger)
    security = SecurityService(ledger, clock=lambda: clock[0], connector=MockMail(mailbox))
    logins = {dev: secrets.token_urlsafe(32) for dev in ("desk-a", "web-a")}
    devices = [dict(account=account, device_id=dev, token=token) for dev, token in logins.items()]
    http = make_server(("127.0.0.1", 0), store, engine, {account: secrets.token_urlsafe(32)}, root,
                       security=security, device_tokens=devices)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    stack.callback(http.server_close)
    stack.callback(http.shutdown)
    config = root / "private.json"
    config.write_text(json.dumps(dict(fixture_port=http.server_port, logins=logins)))
    config.chmod(0o600)
    client, tunnel, admin = ports(3)
    lab = root / "lab"
    subprocess.run([bin_dir / "lab", "-dir", lab, "-https", client, "-grpc", tunnel, "-admin", admin,
                    "-python", sys.executable, "-helper", Path(__file__).with_name("product_grant.py").resolve(),
                    "-product", config], check=True)

    def start(name):
        proc = subprocess.Popen([bin_dir / name], cwd=lab / ("ingress" if name == "gateway" else "computer"),
                                stdin=subprocess.DEVNULL)
        stack.callback(stop, proc)
        return proc

    gateway, connector = start("gateway"), start("connector")
    tokens = [dict(Authorization="Bearer " + (lab / "client" / f"{dev}.token").read_text())
              for dev in ("desk-a", "web-a")]
    tls = ssl.create_default_context(cafile=str(lab / "client/root.crt"))
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=tls), trust_env=False,
                                    timeout=aiohttp.ClientTimeout(total=12)) as session:
        async def wait_online(active=1, devices=None):
            async with deadline(18):
                while True:
                    try:
                        async with session.get("http://" + admin + "/metrics") as r:
                            lines = (await r.text()).splitlines()
                            if (f"ag_agents {active}" in lines and
                                    (devices is None or f"ag_devices {devices}" in lines)):
                                return
                    except aiohttp.ClientError:
                        pass
                    await asyncio.sleep(.08)

        async def call(path, body=None, *, dev=0, status=200, method=None):
            async with session.request(method or ("POST" if body is not None else "GET"),
                                       f"https://{client}/v1/{path}", headers=tokens[dev], json=body,
                                       allow_redirects=False) as r:
                data = await r.json()
                if r.status != status:
                    raise AssertionError((path.split("/")[0], r.status, status, data.get("error")))
                return data

        async def open_events(after, dev=0):
            return await session.ws_connect(f"https://{client}/v1/events?after={after}",
                                            headers=tokens[dev], protocols=("pa-events-v1",))

        async def read_to(ws, start, end):
            seen, cursor = [], start
            while cursor < end:
                packet = await ws.receive_json(timeout=6)
                assert not packet["reset"]
                for row in packet["events"]:
                    assert row["id"] > cursor and "text" not in row and "account" not in row
                    cursor = row["id"]
                    seen.append(row)
                assert cursor == packet["cursor"]
            return seen

        async def result(key, tasks):
            async with deadline(12):
                while True:
                    req = await call("requests/" + key, dev=1)
                    if len(req["dispatches"]) == tasks and all(d["status"] == "completed" for d in req["dispatches"]):
                        return req["dispatches"]
                    await asyncio.sleep(.1)

        await wait_online()
        ws0 = await call("workspace/open", {})
        main = ws0["main_id"]
        event0 = await open_events(ws0["cursor"])
        first = dict(client_request_id="once", entry_id=main, text="准备预算评审，另外整理本周读书笔记")
        attempt = asyncio.create_task(call("requests", first, status=504))
        assert await asyncio.to_thread(engine.commit.wait, 6), "write not admitted"
        stop(connector)
        assert (await attempt)["error"] == "result_unknown"
        engine.reply.set()
        await wait_online(0, 0)
        await event0.close()
        await call("requests/once", status=503)
        assert await asyncio.to_thread(worker.parallel.wait, 5), "two tasks did not run independently"
        connector = start("connector")
        await wait_online()
        receipt = await call("requests/once", dev=1)
        targets = [d["target_id"] for d in receipt["dispatches"]]
        assert len(set(targets)) == 2 and main not in targets
        duplicate = await call("requests", first, status=202)
        assert [d["id"] for d in receipt["dispatches"]] == [d["id"] for d in duplicate["dispatches"]]
        await call("requests", {**first, "text": "changed"}, status=409)
        print("T04 ACK lost after SQLite commit -> unknown -> query + same-key retry; changed body 409")
        follow = dict(client_request_id="next", text="补充一项", entry_id=main, target_id=targets[0])
        await call("requests", follow, dev=1, status=202)
        assert len(worker.calls) == 2 and not worker.overlap
        stop(gateway)
        worker.release.set()
        gateway = start("gateway")
        await wait_online()
        await result("once", 2)
        assert (await result("next", 1))[0]["target_id"] == targets[0]
        assert len(set(worker.calls)) == len(worker.calls) == 3 and not worker.overlap
        primary = await call(f"conversations/{main}/timeline")
        previews = [r["dispatch"] for r in primary["items"] if "dispatch" in r]
        assert len(previews) == 3 and all(len(d["result_preview"]) == 180 and
                                         d["result_preview"] == d["result"] for d in previews)
        for cid in targets:
            thread = await call(f"conversations/{cid}/timeline", dev=1)
            results = [r["dispatch"]["result"] for r in thread["items"] if "dispatch" in r]
            assert len(results) == (2 if cid == targets[0] else 1)
            assert all(text == "done " + "合成结果" * 90 for text in results)
        print("T05/T12 2 concurrent topics, 1 serialized follow-up, 3 effects, preview/full text, both restarts OK")
        snapshot = await call("workspace/open", {}, dev=1)
        assert snapshot["main_id"] == main
        cursor = snapshot["cursor"]
        rows = {c["id"]: c for c in snapshot["conversations"]}
        assert all(rows[c]["unread"] for c in targets)
        desk = await open_events(ws0["cursor"])
        records = await read_to(desk, ws0["cursor"], cursor)
        assert len(records) >= 6
        pos = records[len(records)//2]["id"]
        web = await open_events(pos, 1)
        assert await read_to(web, pos, cursor) == [r for r in records if r["id"] > pos]
        await web.close()
        await desk.close()
        reopened = await open_events(cursor, 1)
        stale = await open_events(cursor + 10000)
        assert (await stale.receive_json(timeout=5)) == dict(events=[], cursor=cursor, reset=True)
        await stale.close()
        ack = dict(result_seq=rows[targets[0]]["latest_result_seq"])
        for _ in range(2):
            await call(f"conversations/{targets[0]}/read", ack)
        final = await call("workspace/open", {}, dev=1)
        delta = await read_to(reopened, cursor, final["cursor"])
        assert [r["kind"] for r in delta] == ["read"]
        states = {c["id"]: c["unread"] for c in final["conversations"]}
        assert not states[targets[0]] and states[targets[1]]
        await reopened.close()
        await wait_online(1, 0)
        print("T07 two-device replay", len(records), "events, invalid cursor reset, read ACK twice -> 1 change")
        with store.tx() as db:
            assert db.execute("SELECT count(*) FROM requests").fetchone()[0] == 2
            assert db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 3
        print("PASS clean socket count, no duplicate task")

        # Exercise approval state over HTTPS, gRPC and the real HTTP adapter.
        # Only the local SQLite fake recipient can possibly consume a decision.
        for i, dev in enumerate(logins):
            assert (await call("security/status", dev=i))["device_id"] == dev

        async def proposal(key):
            draft = dict(subject="Synthetic", body="private-fixture-body-" + key,
                         purpose="local QA", recipient="fixture@example.test", attachments=[],
                         operation_id="draft-" + key)
            action = await call("security/proposals", draft, status=201)
            assert action["status"] == "pending"
            path = "security/approvals/" + action["id"]
            view = await call(path, dev=1)
            assert view["body"] == draft["body"] and view["intent_hash"] == action["intent_hash"]
            return path, dict(decision="approve", operation_id="review-" + key, intent_hash=view["intent_hash"])

        path, authorize = await proposal("approved")
        stop(connector)
        await wait_online(0, 0)
        security.run_once()
        connector = start("connector")
        await wait_online()
        assert (await call(path, dev=1))["status"] == "pending"
        await call(path + "/decision", {**authorize, "intent_hash": "0"*64}, dev=1, status=409)
        assert (await call(path))["receipt"] is None
        assert (await call(path + "/decision", authorize, dev=1))["status"] == "approved"
        security.run_once()
        assert (await call(path))["status"] == "completed"
        await call(path + "/decision", authorize, dev=1)
        security.run_once()
        assert (await call(path))["receipt"]
        rejected, decline = await proposal("rejected")
        assert (await call(rejected + "/decision", {**decline, "decision": "reject"}, dev=1))["status"] == "rejected"
        await call(rejected + "/decision", {**decline, "operation_id": "too-late"}, dev=1, status=409)
        expired, late = await proposal("expired")
        clock[0] += PENDING_SECONDS + 1
        invalid = await call(expired)
        assert (invalid["status"], invalid["invalidation_reason"]) == ("invalidated", "expired")
        await call(expired + "/decision", late, dev=1, status=409)
        security.run_once()
        activity = (await call("security/activity?before=0", dev=1))["events"]
        assert sum(event["kind"] == "completed" for event in activity) == 1
        assert "private-fixture-body-" not in json.dumps(activity)
        with sqlite3.connect(mailbox) as db:
            assert db.execute("SELECT count(*) FROM delivered").fetchone()[0] == 1
        await wait_online(1, 0)
        print("T06/T12 two device identities, pending across restart, stale digest 409, approve twice = 1 mock receipt")
        print("T06 reject + expire cannot execute; activity has no body; real delivery disabled")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("bin", type=Path)
    with tempfile.TemporaryDirectory(prefix="pa-ledger-") as path, ExitStack() as stack:
        asyncio.run(scenario(parser.parse_args().bin.resolve(), Path(path), stack))
