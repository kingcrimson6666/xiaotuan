"""Account-scoped Hermes local gateway adapter. Never retries a prompt submission."""
import asyncio
import hashlib
import ipaddress
import json
import os
import sqlite3
import subprocess
import time
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from security.model_failure import turn_notice


class Uncertain(RuntimeError):
    unknown = True


class Refused(RuntimeError):
    """A JSON-RPC refusal, as opposed to a lost transport acknowledgement."""


class TurnFailed(RuntimeError):
    """A terminal failure carrying proof of the matching admission."""
    unknown = False


def completed(events, admission_id):
    for event in events:
        payload = event.get("payload") or {}
        if (event.get("type") != "message.complete" or not admission_id
                or (payload.get("admission_id") or event.get("admission_id")) != admission_id):
            continue
        if payload.get("status") in ("error", "failed", "cancelled", "canceled", "interrupted", "aborted"):
            raise TurnFailed(turn_notice(payload) or "Hermes 回合未成功完成（" + str(payload["status"]) + "）")
        if payload.get("status") not in ("complete", "completed", "success", "ok"):
            continue
        text = payload.get("text") or payload.get("content")
        if isinstance(text, str) and text.strip():
            return text
    return None


class _Rpc:
    def __init__(self, socket):
        self.socket = socket
        self.serial = 0
        self.notifications = []

    async def call(self, method, **params):
        self.serial += 1
        request_id = self.serial
        packet = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        await self.socket.send(json.dumps(packet, ensure_ascii=False))
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            raw = await asyncio.wait_for(self.socket.recv(), max(.01, deadline - time.monotonic()))
            frame = json.loads(raw)
            if frame.get("id") == request_id and not frame.get("method"):
                if frame.get("error"):
                    error = frame["error"]
                    raise Refused(f"Hermes 拒绝 {method}（RPC {error.get('code')}）")
                return frame["result"]
            event = frame.get("params") or {}
            if isinstance(event, dict) and event.get("type") == "message.complete":
                self.notifications.append(event)
        raise TimeoutError("Hermes RPC 响应超时")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS hermes_bindings (
 account TEXT NOT NULL, conversation_id TEXT NOT NULL, logical_id TEXT NOT NULL,
 PRIMARY KEY(account, conversation_id), UNIQUE(account, logical_id)
);
CREATE TABLE IF NOT EXISTS hermes_proofs (
 account TEXT NOT NULL, submission_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
 text_hash TEXT NOT NULL, replay_epoch TEXT NOT NULL, last_sequence INTEGER NOT NULL,
 admission_id TEXT, answer TEXT, failure TEXT, PRIMARY KEY(account, submission_id)
);
"""


class HermesBackend:
    refused = Refused
    def __init__(self, config):
        from native_sync import NativeDirectory
        self.database = config["database"]
        self.accounts = config["accounts"]
        self.private_transport = config.get("security", {}).get("enabled") is True
        self.tool_accounts = {a for a,s in self.accounts.items()
                              if self.private_transport and s.get("safe_tools") is True}
        self.tool_authority = None
        if self.tool_accounts:
            from security.ipc import AuthorityClient
            self.tool_authority = AuthorityClient(config["security"]["socket"])
        self.executable = config.get("hermes_bin", "hermes")
        self.turn_timeout = float(config.get("turn_timeout", 600))
        self.attach_timeout = float(config.get("attach_timeout", 45))
        homes = [str(Path(item["hermes_home"]).resolve()) for item in self.accounts.values()]
        if len(homes) != len(set(homes)):
            raise ValueError("每个账户需要独立的 Hermes home")
        self.directory = NativeDirectory(self)
        with closing(self._db()) as db, db:
            db.executescript(_SCHEMA)
            for account, settings in self.accounts.items():
                for conv, sid in settings.get("existing_sessions", {}).items():
                    self._save_binding(db, account, conv, sid)

    def _db(self):
        db = sqlite3.connect(self.database, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _save_binding(db, account, conv, logical_id):
        if not all(isinstance(v, str) and v for v in (conv, logical_id)):
            raise ValueError("无效 Hermes 会话绑定")
        db.execute("INSERT OR IGNORE INTO hermes_bindings VALUES(?,?,?)", (account, conv, logical_id))
        binding = db.execute("SELECT logical_id FROM hermes_bindings WHERE account=? AND conversation_id=?",
                             (account, conv)).fetchone()
        if not binding or binding[0] != logical_id:
            raise RuntimeError("逻辑会话绑定冲突")

    def _binding(self, account, conversation):
        if account not in self.accounts:
            raise ValueError("未知账号")
        with closing(self._db()) as db:
            row = db.execute("SELECT logical_id FROM hermes_bindings WHERE account=? AND conversation_id=?",
                             (account, conversation)).fetchone()
        return row[0] if row else None

    def native_bindings(self, store, account):
        return self.directory.refresh(store, account)

    def native_inventory(self, account):
        if self.private_transport:
            if "gateway_transport" not in self.accounts[account]:
                return None
            return self._private_gateway(account).request("inventory")
        from native_sync import inventory

        return inventory(self.accounts[account]["hermes_home"])

    def native_settled(self, account, owners, seen):
        if self.private_transport:
            return self._private_gateway(account).request("settled", owners=owners, seen=list(seen))
        from native_sync import settled_rows

        return settled_rows(self.accounts[account]["hermes_home"], owners, seen)

    def _private_gateway(self, account):
        from security.gateway_transport import PrivateGateway

        return PrivateGateway(self.accounts[account])

    def provision_children(self,store,account):
        # Older ledgers created a Hermes entity only on the first turn. Opening
        # their native directory also makes an empty child selectable.
        with store.tx() as db:
            missing = [r[0] for r in db.execute("""SELECT c.id FROM conversations c WHERE c.account=?
                       AND c.kind='child' AND c.archived=0 AND NOT EXISTS
                       (SELECT 1 FROM hermes_bindings b WHERE (b.account,b.conversation_id)=(c.account,c.id))""",
                       (account,))]
        if missing:
            async def create_missing():
                async with self._connect(account) as rpc:
                    for cid in missing:
                        await self._logical(rpc,account,cid)
            asyncio.run(create_missing())

    def open_child(self, store, account, conversation):
        async def create():
            async with self._connect(account) as rpc:
                return await self._logical(rpc, account, conversation)
        if not self._binding(account,conversation):
            asyncio.run(create())
        return self.native_bindings(store,account)

    def _attach_cli(self, account):
        env = dict(os.environ, HERMES_HOME=self.accounts[account]["hermes_home"])
        command = [self.executable, "gateway", "attach", "--start", "--json"]
        run = subprocess.run(command, env=env, capture_output=True, timeout=self.attach_timeout)
        if run.returncode:
            raise RuntimeError(f"Hermes 本机认证连接失败（退出码 {run.returncode}）")
        try:
            return json.loads(run.stdout)
        except ValueError:
            raise RuntimeError("Hermes 本机认证回执格式与预期协议不符") from None

    def _attach(self, account):
        # Each WebSocket needs its own ticket. The installed Hermes runtime can
        # mint it directly without loading a new CLI process for every page.
        try:
            from hermes_cli.gateway_runtime_attach import attach_gateway
        except ImportError:
            reply = self._attach_cli(account)
        else:
            home = Path(self.accounts[account]["hermes_home"]).resolve(strict=True)
            grant = attach_gateway(home, start=False, recover=True, timeout=self.attach_timeout)
            endpoint = grant.receipt.endpoint
            if not grant.ticket or not endpoint or endpoint.profile_id != str(home):
                raise RuntimeError("Hermes 网关未提供该账号的连接凭证")
            origin = endpoint.api_origin.replace("https:", "wss:", 1).replace("http:", "ws:", 1)
            reply = {"url": origin + "/api/ws", "ticket": grant.ticket, "protocol": "hermes-gateway-v1"}
        try:
            url, ticket, protocol = reply["url"], reply["ticket"], reply["protocol"]
            parsed = urlsplit(url)
            if parsed.scheme not in ("ws", "wss") or not parsed.hostname or parsed.username or parsed.password or parsed.query:
                raise ValueError()
            if parsed.hostname != "localhost" and not ipaddress.ip_address(parsed.hostname).is_loopback:
                raise ValueError()
            if protocol != "hermes-gateway-v1" or not isinstance(ticket, str) or not ticket:
                raise ValueError()
        except (ValueError, TypeError, KeyError):
            raise RuntimeError("Hermes 本机认证回执格式与预期协议不符") from None
        return url, [protocol, "hermes-gateway-ticket." + ticket]

    def describe(self, account):
        """Probe the selected account's authenticated runtime without creating a session."""
        return asyncio.run(self._describe(account))

    async def _describe(self, account):
        async with self._connect(account) as rpc:
            return await self._capabilities(rpc)

    @staticmethod
    async def _capabilities(rpc):
        value = await rpc.call("runtime.describe")
        caps = value.get("capabilities") or []
        if "session-transcript-v1" not in caps:
            raise RuntimeError("Hermes 网关未提供 session-transcript-v1 历史协议")
        return value

    @asynccontextmanager
    async def _connect(self, account):
        private_gateway = self._private_gateway(account) if self.private_transport else None
        options = dict(open_timeout=15, close_timeout=3, max_size=16 * 1024 * 1024)
        try:
            if private_gateway is None:
                from websockets import connect
            else:
                from websockets import unix_connect
        except ImportError:
            raise RuntimeError("Hermes 适配器需要使用安装了 websockets 的 Python 环境") from None
        if private_gateway is None:
            url, protocols = self._attach(account)
            connection = connect(url, subprotocols=protocols, **options)
        else:
            from security.native_relay import PROTOCOL, TICKET_PROTOCOL

            ticket = await asyncio.to_thread(private_gateway.request, "mint", purpose="interactive")
            if not isinstance(ticket, str) or not ticket:
                raise RuntimeError("私有 Hermes 网关未提供连接凭证")
            protocols = [PROTOCOL, TICKET_PROTOCOL + ticket]
            connection = unix_connect(private_gateway.gateway_socket, uri="ws://127.0.0.1/api/ws",
                                      subprotocols=protocols, **options)
        async with connection as socket:
            if socket.subprotocol != protocols[0]:
                raise RuntimeError("Hermes 未确认本机网关协议")
            yield _Rpc(socket)

    async def _logical(self, rpc, account, conversation):
        sid = self._binding(account, conversation)
        if sid:
            return sid
        await self._capabilities(rpc)
        key = hashlib.sha256((account + "\0" + conversation).encode()).hexdigest()
        tools = ["pa_safe"] if account in getattr(self,"tool_accounts",()) else []
        result = await rpc.call("session.create", request_id="pa-" + key, source="cli", toolsets=tools)
        sid = result["session_id"]
        with closing(self._db()) as db, db:
            self._save_binding(db, account, conversation, sid)
        return sid

    def _proof(self, account, conv, sub, text):
        with closing(self._db()) as db:
            row = db.execute("SELECT * FROM hermes_proofs WHERE account=? AND submission_id=?", (account, sub)).fetchone()
        if row and (row["conversation_id"] != conv or row["text_hash"] != hashlib.sha256(text.encode()).hexdigest()):
            raise ValueError("执行标识已绑定其他输入")
        if row and row["failure"]:
            raise TurnFailed(row["failure"])
        return dict(row) if row else None

    def _record(self, account, sub, *, admission=None, answer=None, failure=None):
        with closing(self._db()) as db, db:
            db.execute("""UPDATE hermes_proofs SET admission_id=COALESCE(admission_id,?),
                          answer=COALESCE(answer,?),failure=COALESCE(failure,?)
                          WHERE account=? AND submission_id=?""", (admission, answer, failure, account, sub))

    def run(self, account, conversation, submission, text):
        proof = self._proof(account, conversation, submission, text)
        if proof:
            answer = self.recover(account, conversation, submission, text)
            if answer is None:
                raise Uncertain("先前提交尚无可核实的结果")
            return answer
        return asyncio.run(self._run(account, conversation, submission, text))

    @staticmethod
    def _current_claim(db, account, conv, sub, text):
        # A backend opened on its own can inspect proofs, but cannot authorize a
        # fresh send during recovery without the product coordinator's claim.
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='attempts'").fetchone():
            return False
        row = db.execute("""SELECT 1 FROM attempts a JOIN dispatches d
            ON (d.account,d.id)=(a.account,a.dispatch_id)
            WHERE a.account=? AND a.target_id=? AND a.id=? AND a.text=?
            AND a.status='running' AND a.superseded=0 AND d.submission_id=a.id
            AND d.status='running' AND d.target_id=a.target_id""", (account, conv, sub, text)).fetchone()
        return row is not None

    def _work_key(self, account, conv, sub):
        if account not in getattr(self,"tool_accounts",()):
            return None
        from security.materials import tool_job
        with closing(self._db()) as db:
            row = db.execute("""SELECT r.params FROM attempts a JOIN dispatches d ON
                 (a.account,a.dispatch_id,a.id)=(d.account,d.id,d.submission_id)
                 JOIN requests r ON (r.account,r.id)=(d.account,d.request_id)
                 WHERE a.account=? AND a.id=? AND a.target_id=? AND a.status='running'
                 AND a.superseded=0""",(account,sub,conv)).fetchone()
        return tool_job(row["params"]) if row else None

    async def _run(self, account, conv, sub, text, recovering_claim=False):
        async with self._connect(account) as rpc:
            sid = await self._logical(rpc, account, conv)
            snapshot = await rpc.call("session.resume", session_id=sid)
            if snapshot.get("session_id") != sid:
                raise RuntimeError("Hermes 会话快照目标不匹配")
            epoch, seq = snapshot["replay_epoch"], snapshot["last_sequence"]
            digest = hashlib.sha256(text.encode()).hexdigest()
            with closing(self._db()) as db, db:
                if recovering_claim:
                    # Recovery may race a user redirect while authenticating. Fence
                    # the eligibility check and outbound intention in one transaction.
                    db.execute("BEGIN IMMEDIATE")
                    if not self._current_claim(db, account, conv, sub, text):
                        return None
                claimed = db.execute("""INSERT OR IGNORE INTO hermes_proofs
                    (account,submission_id,conversation_id,text_hash,replay_epoch,last_sequence)
                    VALUES(?,?,?,?,?,?)""", (account, sub, conv, digest, epoch, seq)).rowcount
            if not claimed:
                raise Uncertain("该提交已经开始，请核对原回合")
            work = self._work_key(account,conv,sub)
            if work:
                try:
                    ref = snapshot.get("stored_session_id") or sid
                    await asyncio.to_thread(self.tool_authority.workspace_tool,"start",account,
                                                     work,ref,sub,conv)
                except Exception:
                    self._record(account,sub,failure="任务授权已失效，请重新选择资料")
                    raise TurnFailed("任务授权已失效，请重新选择资料") from None
                # The managed pre_llm_call hook attaches the active task scope to
                # the inference request. Keep the persisted user text byte exact.
            try:
                return await self._submit_observe(rpc,account,sid,sub,text,epoch,seq)
            finally:
                if work:
                    await asyncio.to_thread(self.tool_authority.workspace_tool,"finish",account,work,sub)

    async def _submit_observe(self,rpc,account,sid,sub,text,epoch,seq):
        try:
            receipt = await rpc.call("prompt.submit", session_id=sid, submission_id=sub, text=text)
        except Refused as exc:
            self._record(account, sub, failure=str(exc))
            raise
        except Exception:
            raise Uncertain("提交回执未确认，请核对原回合") from None
        admission = receipt.get("admission_id")
        if not isinstance(admission, str) or not admission or (receipt.get("ref") or {}).get("session_id") != sid:
            raise Uncertain("无法验证提交回执中的会话与受理编号")
        self._record(account, sub, admission=admission)
        try:
            answer = await self._observe(rpc, account, sid, sub, admission, epoch, seq, self.turn_timeout)
        except TurnFailed:
            raise
        except Exception:
            raise Uncertain("Hermes 已受理，连接中断或结果暂不可核实") from None
        if answer is None:
            raise Uncertain("Hermes 已受理，在等待期限内未找到本回合的结果")
        return answer

    async def _observe(self, rpc, account, sid, sub, admission, epoch, seq, wait):
        deadline = time.monotonic() + wait
        while True:
            replay = await rpc.call("session.events.since", session_id=sid, replay_epoch=epoch, last_sequence=seq)
            replayed = replay.get("events") or []
            events = [e for e in list(rpc.notifications) + replayed
                      if e.get("session_id", sid) == sid]
            rpc.notifications.clear()
            if not admission:
                for e in events:
                    payload = e.get("payload") or {}
                    source = payload.get("persisted_turn") or {}
                    if source.get("submission_id") == sub:
                        admission = payload.get("admission_id") or e.get("admission_id")
                        if admission:
                            self._record(account, sub, admission=admission)
                            break
            try:
                answer = completed(events, admission)
            except TurnFailed as exc:
                self._record(account, sub, failure=str(exc))
                raise
            if answer is not None:
                for event in events:
                    payload=event.get("payload") or {}
                    turn=payload.get("persisted_turn") or {}
                    raw=turn.get("final_assistant_row_id")
                    if (raw is not None and event.get("type")=="message.complete" and
                        (payload.get("admission_id") or event.get("admission_id"))==admission and
                        turn.get("submission_id",sub)==sub):
                        with closing(self._db()) as db, db:
                            if db.execute("SELECT 1 FROM sqlite_master WHERE name='inbox_native_links'").fetchone():
                                db.execute("""INSERT OR IGNORE INTO inbox_native_links
                                    SELECT account,conversation_id,submission_id,? FROM hermes_proofs
                                    WHERE account=? AND submission_id=?""",(str(raw),account,sub))
                        break
                self._record(account, sub, answer=answer)
                return answer
            # A failed turn may lack a transcript row or a message.complete
            # admission id. The authenticated history watcher independently
            # binds the terminal receipt and writes just a safe failure notice.
            if admission:
                with closing(self._db()) as db:
                    terminal = db.execute("""SELECT failure FROM hermes_proofs
                        WHERE account=? AND submission_id=? AND admission_id=? AND answer IS NULL""",
                        (account, sub, admission)).fetchone()
                if terminal and terminal[0]:
                    raise TurnFailed(terminal[0])
            if (replay.get("snapshot_required") or replay.get("reset") or replay.get("resync_required")
                    or time.monotonic() >= deadline):
                return None
            positions = [e.get("seq", e.get("sequence")) for e in replayed if e.get("session_id", sid) == sid]
            seq = max([seq] + [pos for pos in positions if type(pos) is int])
            await asyncio.sleep(min(.45, max(0., deadline - time.monotonic())))

    def recover(self, account, conversation, submission, text):
        proof = self._proof(account, conversation, submission, text)
        if not proof:
            with closing(self._db()) as db:
                if not self._current_claim(db, account, conversation, submission, text):
                    return None
            # The intent is committed before the sole prompt.submit call. Its
            # absence for this still-current durable claim proves it was not sent.
            return asyncio.run(self._run(account, conversation, submission, text, recovering_claim=True))
        if proof["answer"] is not None:
            return proof["answer"]
        return asyncio.run(self._recover(account, conversation, submission, proof))

    async def _recover(self, account, conversation, sub, proof):
        sid = self._binding(account, conversation)
        if not sid:
            return None
        async with self._connect(account) as rpc:
            snap = await rpc.call("session.resume", session_id=sid)
            if snap.get("session_id") != sid:
                return None
            pending = next((p for p in snap.get("pending_submissions", [])
                            if (p.get("submission_id") or p.get("input_id")) == sub), {})
            admission = proof["admission_id"] or pending.get("admission_id")
            if pending.get("status") == "unknown":
                return None
            return await self._observe(rpc, account, sid, sub, admission, proof["replay_epoch"],
                                       proof["last_sequence"], self.turn_timeout if pending else 0)

    def history(self, account, product_conversation_id, cursor=None):
        sid = self._binding(account, product_conversation_id)
        if not sid:
            return {"rows": [], "cursor": cursor, "reset": False, "has_more": False}
        page = asyncio.run(self._history(account, sid, cursor))
        ids = [int(key) for row in page["rows"] if (key := row["row_id"]).isascii()
               and key.isdecimal() and len(key) <= 19 and 0 < int(key) < 2**63]
        if ids:
            if self.private_transport:
                links = self._private_gateway(account).request("lineage", logical=sid, row_ids=ids)
            else:
                from native_sync import compaction_links

                links = compaction_links(self.accounts[account]["hermes_home"], sid, ids)
            for row in page["rows"]:
                # Never copy lineage from transcript metadata supplied by a client.
                if row["row_id"] in links:
                    row["lineage"] = links[row["row_id"]]
        return page

    async def _history(self, account, sid, cursor):
        async with self._connect(account) as rpc:
            params = {"session_id": sid, "limit": 100, "order": "oldest"}
            if cursor is not None:
                params["cursor"] = cursor
            page = await rpc.call("session.transcript", **params)
            if page.get("session_id") != sid or not isinstance(page.get("rows"), list):
                raise RuntimeError("Hermes 历史分页目标或格式不符")
            wire_rows = page["rows"]
            # Tool outputs may have only a tool_call_id. They are not original
            # user/assistant statements and do not have a transcript anchor.
            rows = [self._row(raw) for raw in wire_rows
                    if raw.get("row_kind", "message") == "message"
                    and raw.get("role") in ("user", "assistant")
                    and (raw.get("text") or raw.get("content"))]
            if wire_rows and not page.get("next_cursor"):
                raise RuntimeError("Hermes 历史缺少游标")
            return {"rows": rows, "cursor": page.get("next_cursor"), "reset": bool(page.get("reset")),
                    "has_more": bool(wire_rows)}

    @staticmethod
    def _row(raw):
        key = raw.get("row_id") if raw.get("row_id") is not None else raw.get("_row_id")
        if key is None:
            raise RuntimeError("Hermes 历史行缺少稳定来源编号")
        stamp = raw.get("timestamp")
        if isinstance(stamp, (int, float)):
            stamp = datetime.fromtimestamp(stamp, timezone.utc).isoformat()
        turn = raw.get("persisted_turn") or {}
        flags={k:raw[k] for k in ("partial","streaming","tool_calls","labels","display_kind","kind","status",
                                   "interrupted","error_surface","display_metadata") if k in raw}
        return {**flags,"awaiting_settlement":raw.get("role")=="assistant",
                "row_id": str(key), "row_kind": raw.get("row_kind", "message"),
                "role": raw.get("role"), "text": raw.get("text") or raw.get("content") or "",
                "timestamp": stamp, "truncated": bool(raw.get("truncated")),
                "submission_id": raw.get("submission_id") or turn.get("submission_id"),
                "admission_id": raw.get("admission_id") or turn.get("admission_id")}
