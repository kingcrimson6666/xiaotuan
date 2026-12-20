"""Use Hermes' visible transcript when resuming a compacted native conversation.

The runtime resume owns UI state, message identities, tools and subscriptions.
Only session.transcript distinguishes internal compaction rows from the user
text that may share their physical row ID. Neither payload is a new turn.
"""
import json
from dataclasses import dataclass, field


def visible_page(result):
    rows = result.get("rows")
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("invalid transcript")
    return {**result, "rows": [r for r in rows if r.get("row_kind") != "compaction"]}


def _key(row):
    value = row.get("row_id", row.get("_row_id"))
    return str(value) if type(value) in (int, str) else None


def _possibly_compacted(message):
    # A marker in ordinary user text can trigger verification but cannot
    # authorize a change. Only the gateway's typed compaction rows can do so.
    return (message.get("archived") or message.get("_compressed_summary")
            or "END OF CONTEXT SUMMARY" in str(message.get("content", "")))


@dataclass
class ResumeProjection:
    session_id: str
    resume: dict
    keys: set
    marked: set = field(default_factory=set)
    visible: dict = field(default_factory=dict)
    cursors: set = field(default_factory=set)
    received: int = 0

    @classmethod
    def begin(cls, requested, result):
        messages = result.get("messages")
        if not messages:
            return None
        if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
            raise ValueError("invalid resume")
        if not any(map(_possibly_compacted, messages)):
            return None
        sid = result.get("session_id")
        if not isinstance(sid, str) or not sid or not requested or requested not in (sid, result.get("stored_session_id")):
            raise ValueError("session changed")
        return cls(sid, result, {k for m in messages if (k := _key(m)) is not None})

    def request(self, cursor=None):
        params = {"session_id": self.session_id, "limit": 100, "order": "oldest"}
        if cursor is not None:
            params["cursor"] = cursor
        return {"jsonrpc": "2.0", "method": "session.transcript", "params": params}

    def accept(self, page):
        # A cursorless read of a compacted session starts with reset=true.
        # Only a reset after consuming a page invalidates this snapshot.
        if page.get("session_id") != self.session_id or (self.cursors and page.get("reset")):
            raise ValueError("history changed")
        rows = page.get("rows")
        if not isinstance(rows, list):
            raise ValueError("history missing")
        if not rows:
            return None
        cursor = page.get("next_cursor")
        token = json.dumps(cursor, sort_keys=True)
        if not cursor or token in self.cursors or len(self.cursors) >= 128:
            raise ValueError("history did not advance")
        self.cursors.add(token)
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("invalid history row")
            key = _key(row)
            if key not in self.keys:
                continue
            kind = row.get("row_kind", "message")
            if kind == "compaction":
                self.marked.add(key)
            elif kind == "message" and row.get("role") in ("user", "assistant"):
                if key in self.visible:
                    raise ValueError("ambiguous display row")
                text = row.get("text") or row.get("content")
                self.received += len(text) if isinstance(text, str) else 0
                if self.received > 2 * 1024 * 1024:
                    raise ValueError("history exceeds resume budget")
                self.visible[key] = (row.get("role"), text, row.get("truncated"))
        return self.request(cursor)

    def finish(self):
        items = []
        for original in self.resume["messages"]:
            key = _key(original)
            if key not in self.marked:
                # A literal delimiter in an ordinary prompt must remain visible.
                if ((original.get("_compressed_summary")
                     or "END OF CONTEXT SUMMARY" in str(original.get("content", "")))
                        and self.visible.get(key, ())[:2] != (original.get("role"), original.get("content"))):
                    raise ValueError("incomplete display projection")
                items.append(original)
                continue
            if key not in self.visible:
                continue  # a stand-alone context summary, never an answer
            role, text, truncated = self.visible[key]
            if role != original.get("role") or truncated or not isinstance(text, str) or not text:
                raise ValueError("unverified display row")
            item = {k: original[k] for k in ("row_id", "_row_id", "message_id", "message_uid", "role",
                    "timestamp", "archived", "_db_persisted", "display_metadata", "display_kind") if k in original}
            items.append(dict(item, content=text))
        return dict(self.resume, messages=items, message_count=len(items))
