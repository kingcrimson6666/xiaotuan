"""Adapter for selected OpenAI models, behind the existing Hermes protocol checks.

This module receives validated data only. It cannot choose a host, credentials,
server-side tools, a conversation ID or a previous response ID. All proposed
function calls must still pass the runtime's tool policy and output screening.
"""
from collections import OrderedDict
import hashlib
import json
import re
import secrets
import threading
import time

from .tool_protocol import MAX_CALLS, check, parse_call, strict_loads


def use_responses(host, route, model, request):
    return (host == "api.openai.com" and route == "/v1/chat/completions"
            and bool(re.match(r"^gpt-6(?:[.-]|$)", model)) and bool(request.get("tools")))


def _json(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


class ToolHistory:
    """Short-lived, process-local replay of opaque reasoning attached to a call.

    Cache entries are keyed by the selected identity, exact input prefix,
    approved tools and matching tool call. No lookup by a caller-supplied ID
    alone. Expired entries are optional; validated history remains usable.
    """
    def __init__(self):
        self._entries = OrderedDict()
        self._lock = threading.Lock()

    def lookup(self, key, *, put=None):
        now = time.monotonic()
        with self._lock:
            while self._entries and next(iter(self._entries.values()))[0] < now - 300:
                self._entries.popitem(last=False)
            if put is not None and len(put) <= 131072:
                self._entries.pop(key, None)
                self._entries[key] = (now, put)
                while len(self._entries) > 8:
                    self._entries.popitem(last=False)
                return None
            return self._entries.get(key, (None, None))[1]


def _message_text(message):
    content = message.get("content") or ""
    return content if isinstance(content, str) else "".join(part["text"] for part in content)


def _call_item(call):
    function = call["function"]
    return dict(type="function_call", call_id=call["id"], name=function["name"],
                arguments=function["arguments"])


def _key(prefix, text, calls):
    h = prefix.copy()
    normalized = [(c["id"], c["function"]["name"], strict_loads(c["function"]["arguments"]))
                  for c in calls]
    h.update(json.dumps([text, normalized], sort_keys=True, allow_nan=False).encode())
    return h.digest()


class ResponseTurn:
    def __init__(self, approved, credential, history):
        self.request = approved
        self.history = history
        self.allowed = [tool["function"]["name"] for tool in approved["tools"]]
        # Only an in-memory digest is retained. Credential changes invalidate
        # all previous reasoning without exposing an account identifier.
        self.prefix = hashlib.sha256(credential.encode("ascii"))
        self.prefix.update(_json([approved["model"], self.allowed]))

    def body(self):
        source = self.request
        check(not source.get("stop") and source["max_completion_tokens"] >= 16)
        items = []
        remaining = 262144
        for msg in source["messages"]:
            role, text = msg["role"], _message_text(msg)
            calls = msg.get("tool_calls")
            if role == "tool":
                items.append(dict(type="function_call_output", call_id=msg["tool_call_id"], output=text))
            elif calls:
                saved = self.history.lookup(_key(self.prefix, text, calls))
                if saved and len(saved) <= remaining:
                    items.extend(strict_loads(saved))
                    remaining -= len(saved)
                else:
                    if text:
                        items.append(dict(role=role, content=text))
                    items.extend(map(_call_item, calls))
            else:
                items.append(dict(role=role, content=text))
            self.prefix.update(json.dumps(msg, sort_keys=True, allow_nan=False).encode())
        fields = dict(model=source["model"], input=items, store=False, stream=False,
                      max_output_tokens=source["max_completion_tokens"],
                      tools=[dict(type="function", strict=False, **tool["function"])
                             for tool in source["tools"]])
        if source.get("response_format", {}).get("type") == "json_object":
            fields["text"] = {"format": {"type": "json_object"}}
        return _json(fields)

    def reply(self, raw):
        response = strict_loads(raw)
        check(isinstance(response, dict) and not response.get("error"))
        incomplete = response.get("status") == "incomplete"
        if incomplete:
            detail = response.get("incomplete_details")
            check(isinstance(detail, dict) and detail.get("reason") == "max_output_tokens")
        else:
            check(response.get("status") == "completed")
        output = response.get("output")
        check(isinstance(output, list) and 1 <= len(output) <= 128)
        calls, text, replay = [], [], []
        seen = set()
        for item in output:
            check(isinstance(item, dict))
            kind = item.get("type")
            if kind == "reasoning":
                opaque = item.get("encrypted_content")
                if isinstance(opaque, str) and opaque:
                    replay.append(dict(type=kind, encrypted_content=opaque, summary=[]))
            elif kind == "message":
                check(item.get("role") == "assistant" and isinstance(item.get("content"), list))
                for part in item["content"]:
                    check(isinstance(part, dict) and part.get("type") in ("output_text", "refusal"))
                    value = part.get("text" if part["type"] == "output_text" else "refusal")
                    check(isinstance(value, str))
                    text.append(value)
                    replay.append(dict(role="assistant", content=value))
            elif kind == "function_call":
                check(not incomplete and len(calls) < MAX_CALLS and item.get("status", "completed") == "completed")
                call = {"id": item.get("call_id"), "type": "function",
                        "function": {"name": item.get("name"), "arguments": item.get("arguments")}}
                parse_call(call, self.allowed)
                check(call["id"] not in seen)
                seen.add(call["id"])
                calls.append(call)
                replay.append(_call_item(call))
            else:
                check(False)
        content = "".join(text)
        check(content.strip() or calls)
        if calls and any(i.get("type") == "reasoning" for i in replay):
            self.history.lookup(_key(self.prefix, content, calls), put=_json(replay))
        message = {"role": "assistant", "content": content or None}
        if calls:
            message["tool_calls"] = calls
        finish = "tool_calls" if calls else "length" if incomplete else "stop"
        return self._chat(message, finish, response.get("usage"))

    def _chat(self, message, finish, counts):
        common = dict(id="chatcmpl-" + secrets.token_hex(12), model=self.request["model"],
                      created=int(time.time()))
        usage = {}
        if isinstance(counts, dict):
            prompt, completion = counts.get("input_tokens"), counts.get("output_tokens")
            if all(type(x) is int and 0 <= x <= 100000000 for x in (prompt, completion)):
                usage = {"usage": dict(prompt_tokens=prompt, completion_tokens=completion,
                                       total_tokens=prompt+completion)}
        if not self.request.get("stream"):
            choice = dict(index=0, message=message, finish_reason=finish)
            return _json(dict(**common, object="chat.completion", choices=[choice], **usage))
        # This service already buffers the entire response until it can be
        # reviewed. Issue only complete content/calls and a final finish frame.
        def frame(choices, extra=None):
            obj = dict(**common, object="chat.completion.chunk", choices=choices, **(extra or {}))
            return b"data: " + _json(obj) + b"\n\n"
        if "tool_calls" in message:
            message["tool_calls"] = [dict(call, index=i) for i, call in enumerate(message["tool_calls"])]
        chunks = [frame([dict(index=0, delta=message, finish_reason=None)]),
                  frame([dict(index=0, delta={}, finish_reason=finish)])]
        if usage and self.request.get("stream_options", {}).get("include_usage"):
            chunks.append(frame([], usage))
        return b"".join(chunks) + b"data: [DONE]\n\n"
