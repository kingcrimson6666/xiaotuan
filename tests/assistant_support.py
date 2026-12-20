from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4
from engine import Engine
from store import Store
from assistant.service import Assistant


class Fixture:
    def __init__(self):
        self.temp = TemporaryDirectory()
        self.children = {}
        self.submissions = {}
        self.restart()

    def restart(self):
        self.store = Store(Path(self.temp.name) / "workspace.sqlite")
        self.assistant = Assistant(self.store, ("a","b"), clock=lambda:self.now)
        self.engine = Engine(self.store, object(), clock=lambda:self.now, inline_routing=True)
        self.store.open("a")
        self.store.open("b")

    def close(self):
        self.temp.cleanup()

    def set_time(self, at):
        self.now = datetime.fromisoformat(at)

    def child(self, name):
        if name not in self.children:
            self.children[name] = self.store.create("a",name)["id"]
        return self.children[name]

    def legacy_fragment(self, main, text):
        """Recreate a stale index entry from before split messages inherited opt-outs."""
        from assistant import memory

        parts = ["不记这段，分析草稿", text]
        route = [dict(action="new", text=t, title="任务") for t in parts]
        with patch.object(self.store, "assistant", None), patch.object(self.engine, "router", return_value=route):
            self.engine.submit("a", "split", main, "，另外".join(parts))
        with self.store.tx(True) as db:
            row, = db.execute("""SELECT conversation_id, id, created_at FROM records
                WHERE account='a' AND role='user' AND text=?""", (text,))
            memory.ingest(db, "a", row["conversation_id"], row["id"], "user", text, row["created_at"])
            return row["conversation_id"]

    def send(self, name, text):
        rid = uuid4().hex
        self.submissions[rid] = ("a", rid, self.child(name), text)
        self.replay(rid)
        return rid

    def replay(self, rid):
        self.engine.submit(*self.submissions[rid],timezone="Asia/Shanghai")

    def state(self, account="a"):
        return self.assistant.state(account)

    def drain(self):
        for _ in range(20):
            if not self.assistant.tick():
                return
        raise AssertionError("队列未清空")

    def cmd(self, action, target, payload=None, account="a", key=None):
        return self.assistant.command(account,dict(command_id=key or uuid4().hex,action=action,
                                      target_id=target,payload=payload or {}))

    def deliveries(self):
        return self.state()["deliveries"]

    def active_triggers(self):
        return sorted(i["remind_at"] for i in self.state()["items"] if i.get("remind_at"))
