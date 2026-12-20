"""Install as an account-specific Hermes home plugin. No write tools or cached facts."""
import json
import sys
from pathlib import Path
from agent.memory_provider import MemoryProvider

CONFIG = Path(__file__).with_name("pa.json")


class PersonalMemory(MemoryProvider):
    @property
    def name(self):
        return "pa_secretary"

    def is_available(self):
        return CONFIG.is_file()

    def initialize(self, session_id, **kwargs):
        self.config = json.loads(CONFIG.read_text(encoding="utf8"))
        self.session_id = session_id
        root = self.config["root"]
        if root not in sys.path:
            sys.path.append(root)

    def get_tool_schemas(self):
        return []

    def prefetch(self, query, *, session_id=""):
        if getattr(sys.modules.get("agent.turn_context"), "PA_EPHEMERAL_VERSION", None) != 1:
            return ""
        from security.memory_relay import recall_for_turn, request_recall

        sid = session_id or self.session_id
        if "recall_socket" in self.config:
            return request_recall(self.config["recall_socket"], sid, query)
        return recall_for_turn(self.config["database"], self.config["account"], sid, query)


def register(ctx):
    ctx.register_memory_provider(PersonalMemory())
