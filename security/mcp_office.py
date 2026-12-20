"""Read-only workspace MCP server. One seccomp-filtered process per invocation."""
import json
import math
import os
from pathlib import Path
import re
import sys

if __package__:
    from .compute_worker import isolate, rows_from
    from .mcp_catalogue import NAME, VERSION, REVISION, LINE, available, envelope
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from compute_worker import isolate, rows_from
    from mcp_catalogue import NAME, VERSION, REVISION, LINE, available, envelope


def profile(text):
    rows = rows_from(text)
    if not rows:
        raise ValueError()
    repeated = len(rows) - len({tuple(row.values()) for row in rows})
    fields = []
    for key in list(rows[0])[:12]:
        actual = [r[key] for r in rows if r[key]]
        item = {"name": key, "missing": len(rows) - len(actual), "distinct": len(set(actual))}
        try:
            values = [float(x) for x in actual]
            if values and all(map(math.isfinite, values)):
                total = math.fsum(values)
                if math.isfinite(total):
                    item.update(min=min(values), max=max(values), total=total)
        except (ValueError, OverflowError):
            pass
        fields.append(item)
    return {"rows": len(rows), "columns": len(rows[0]), "duplicates": repeated, "profile": fields,
            "truncated": len(fields) != len(rows[0])}


TASK = re.compile(r"^\s*(?:[-*]\s*)?\[([ xX])\]|(?:待办|负责人|跟进|截止|行动项|需要|承诺|TODO\b|ACTION\b)", re.I)
DATE = re.compile(r"(?<!\d)20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?(?!\d)")


def actions(text):
    matches = []
    for n, line in enumerate(text.splitlines(), 1):
        flag = TASK.search(line)
        if flag:
            if len(matches) == 12:
                return {"actions": matches, "truncated": True}
            day = DATE.search(line)
            matches.append({"line": n, "excerpt": line.strip()[:110], "date_text": day[0] if day else None,
                            "checked": flag[1].lower() == "x" if flag[1] else None})
    return {"actions": matches, "truncated": False}


TOOLS = {"table_profile": profile, "extract_actions": actions}


def tool_result(name, arguments):
    if (name not in TOOLS or type(arguments) is not dict or set(arguments) != {"text"}
            or type(arguments["text"]) is not str or len(arguments["text"].encode()) > 1048576):
        raise ValueError()
    value = TOOLS[name](arguments["text"])
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(encoded.encode()) > 6300:
        raise ValueError()
    return {"content": [{"type": "text", "text": encoded}], "isError": False}


def serve():
    # No resources, sampling, file paths, prompts, dynamic registration or network.
    state = "new"
    for _ in range(8):
        line = sys.stdin.buffer.readline(LINE + 1)
        if not line:
            return
        if len(line) > LINE or not line.endswith(b"\n"):
            return
        req = json.loads(line)
        if (type(req) is not dict or req.get("jsonrpc") != "2.0"
                or not set(req) <= {"jsonrpc", "id", "method", "params"}):
            return
        method = req.get("method")
        args = req.get("params", {})
        if method == "notifications/initialized" and "id" not in req and state == "initialized":
            state = "ready"
            continue
        request_id = req.get("id")
        if type(request_id) not in (int, str) or type(args) is not dict:
            return
        if state == "new" and method == "initialize":
            result = {"protocolVersion": VERSION, "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": NAME, "version": REVISION}}
            state = "initialized"
        elif state == "ready" and method == "tools/list":
            result = {"tools": available()}
        elif state == "ready" and method == "tools/call":
            try:
                result = tool_result(args["name"], args["arguments"])
            except (KeyError, ValueError, TypeError, MemoryError):
                result = {"isError": True, "content": [{"type": "text", "text": "Invalid data"}]}
        elif method == "ping":
            result = {}
        else:
            print(json.dumps(envelope(id=request_id, error={"code": -32601, "message": "Unsupported method"})),
                  flush=True)
            continue
        print(json.dumps(envelope(id=request_id, result=result), ensure_ascii=False), flush=True)


if __name__ == "__main__":
    try:
        if sys.flags.isolated != 1 or not sys.flags.no_site:
            raise RuntimeError()
        isolate()
        serve()
    except BaseException:
        os._exit(1)
