"""Run the bundled Hermes Kanban router on its own data, without a dispatcher."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import threading
import select
import time

PREFIX = "plugins/kanban/"
SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
ID = re.compile(r"[A-Za-z0-9_-]{1,100}")
CARD = {"title", "body", "assignee", "priority"}
STATUS = {"triage", "todo", "ready", "blocked", "done"}
BOARD = {"name", "description", "color", "icon"}
FIELDS = {
    ("POST", "boards"): BOARD | {"slug"},
    ("PATCH", "boards/:id"): BOARD,
    ("DELETE", "boards/:id"): set(),
    ("POST", "tasks"): CARD | {"parents", "triage", "workspace_kind", "idempotency_key"},
    ("PATCH", "tasks/:id"): CARD | {"status", "summary", "result", "block_reason"},
    ("DELETE", "tasks/:id"): set(),
    ("POST", "tasks/:id/comments"): {"author", "body"},
    ("POST", "tasks/bulk"): {"ids", "status", "priority", "archive", "summary", "assignee"},
    ("POST", "links"): {"parent_id", "child_id"},
    ("DELETE", "links"): {"parent_id", "child_id"},
}
READS = {"board", "boards", "projects", "orchestration", "profiles", "tasks/:id", "tasks/:id/log"}


def validate(method, path, query, body):
    """Match management operations independently of the desktop action manifest."""
    if not path.startswith(PREFIX):
        raise ValueError()
    suffix = path[len(PREFIX):]
    parts = suffix.split("/")
    if len(parts) >= 2 and not (parts == ["tasks", "bulk"] and method == "POST"):
        check = SLUG if parts[0] == "boards" else ID
        if not check.fullmatch(parts[1]):
            raise ValueError()
        parts[1] = ":id"
    route = "/".join(parts)
    fields = FIELDS.get((method, route))
    if not ((method == "GET" and route in READS and body is None) or fields is not None):
        raise ValueError()
    params = dict(query)
    if params.pop("profile", "default") != "default":
        raise ValueError()
    allowed = {"board"} if parts[0] in {"board", "tasks", "links"} else set()
    if route in ("board", "boards"):
        allowed.add("include_archived")
    if route == "tasks/:id/log":
        allowed.add("tail")
    if set(params) - allowed or not SLUG.fullmatch(params.get("board", "default")):
        raise ValueError()
    if params.get("include_archived", "false") not in ("true", "false") or params.get("tail", "16384") != "16384":
        raise ValueError()
    if body is not None and not isinstance(body, dict):
        raise ValueError()
    data = dict(body or {})
    # The desktop can include these empty fields by default.
    for key in ("workspace_path", "project_id", "default_workdir", "model_override", "provider_override",
                "reasoning_effort", "skills", "goal_mode"):
        if data.get(key) in (None, "", False):
            data.pop(key, None)
    if set(data) - (fields or set()):
        raise ValueError()
    if (data.get("assignee") not in (None, "")
            or data.get("workspace_kind") not in (None, "scratch")
            or data.get("author", "desktop") != "desktop"
            or data.get("status", "todo") not in STATUS):
        raise ValueError()
    if route == "tasks" and not data.get("assignee"):
        data.pop("assignee", None)
    if not SLUG.fullmatch(data.get("slug", "default")):
        raise ValueError()
    for key, val in data.items():
        if key in ("ids", "parents"):
            if not isinstance(val, list) or len(val) > 30 or not all(ID.fullmatch(i) for i in val):
                raise ValueError()
        elif key in ("triage", "archive"):
            if type(val) is not bool:
                raise ValueError()
        elif key == "priority":
            if type(val) is not int or not -10000 <= val <= 10000:
                raise ValueError()
        elif key in ("child_id", "parent_id"):
            if not ID.fullmatch(val):
                raise ValueError()
        elif val is not None and (not isinstance(val, str) or len(val) > 36000 or "\0" in val):
            raise ValueError()
    return [method, suffix, params, data if body is not None else None]


def sanitized(result, root):
    if isinstance(result, dict):
        return {k: sanitized(v, root) for k, v in result.items()
                if k not in {"db_path", "new_path", "workspace_path", "default_workdir", "log_path", "path", "home"}}
    if isinstance(result, list):
        return [sanitized(v, root) for v in result]
    if isinstance(result, str):
        return result.replace(str(root), "[看板]")
    return result


class Boards:
    def __init__(self, state):
        self.root = Path(state) / "board-data"
        self.python = os.getenv("XT_BOARDS_PYTHON", "")
        self.source = os.getenv("XT_BOARDS_SOURCE", "")
        self.lock = threading.Lock()
        self.child = self.timer = None

    def _end(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        child, self.child = self.child, None
        if child is not None:
            child.stdin.close()
            try:
                child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=2)
            finally:
                child.stdout.close()

    def _expire(self):
        with self.lock:
            if threading.current_thread() is self.timer:
                self._end()

    def close(self):
        with self.lock:
            self._end()

    def _exchange(self, request):
        # Only a single request in flight per private board database. The
        # worker has no listening socket. Release it after a short idle spell.
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        if self.child is None or self.child.poll() is not None:
            self._end()
            self.child = subprocess.Popen(
                [self.python, "-I", "-B", str(Path(__file__).with_name("native_board_child.py")), self.source],
                cwd=self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
                stderr=subprocess.DEVNULL, close_fds=True,
                env={"PATH": "/usr/bin:/bin", "HOME": str(self.root), "HERMES_HOME": str(self.root),
                     "XDG_CONFIG_HOME": str(self.root), "LANG": "C.UTF-8", "NO_COLOR": "1"},
            )
        child = self.child
        deadline = time.monotonic() + 11
        frame = memoryview(json.dumps(request, ensure_ascii=False).encode() + b"\n")
        buf = bytearray()
        while frame:
            if not select.select([], [child.stdin], [], max(0, deadline-time.monotonic()))[1]:
                raise TimeoutError()
            sent = os.write(child.stdin.fileno(), frame[:4096])
            if not sent:
                raise BrokenPipeError()
            frame = frame[sent:]
        while not buf.endswith(b"\n"):
            if not select.select([child.stdout], [], [], max(0, deadline-time.monotonic()))[0]:
                raise TimeoutError()
            chunk = os.read(child.stdout.fileno(), 65536)
            if not chunk or len(buf)+len(chunk) > 2_700_000:
                raise ValueError()
            buf.extend(chunk)
        result = json.loads(buf)
        self.timer = threading.Timer(18, self._expire)
        self.timer.daemon = True
        self.timer.start()
        return result

    def __call__(self, verb, path, query, body):
        try:
            request = validate(verb, path, query, body)
        except (TypeError, ValueError):
            return [403, {"detail": "看板仅支持整理任务，执行、分派和外部路径需另行授权。"}]
        # The isolated board has neither a running dispatcher nor connected profiles.
        if request[1] == "profiles":
            return [200, {"profiles": [{"name": "default", "description": "个人看板"}]}]
        if request[1] == "projects":
            return [200, {"projects": []}]
        if request[1] == "orchestration":
            return [200, dict(orchestrator_profile="", default_assignee="", auto_decompose=False,
                              auto_promote_children=False, resolved_default_assignee="",
                              resolved_orchestrator_profile="", active_profile="default")]
        if not (Path(self.python).is_absolute() and Path(self.source).is_absolute()):
            return [503, {"detail": "当前云电脑还未挂载 Hermes 看板。"}]
        if not self.lock.acquire(timeout=12):
            return [503, {"detail": "看板正忙，请刷新后核对。"}]
        try:
            self.root.mkdir(mode=0o700, exist_ok=True)
            if self.root.is_symlink() or self.root.stat().st_mode & 0o077:
                raise PermissionError()
            code, result = self._exchange(request)
            if code == 200 and isinstance(result, dict):
                return [200, sanitized(result, self.root)]
            messages = {400: "请检查看板名称和任务内容。", 404: "找不到这个看板或任务。",
                        409: "请先完成前置任务，再把卡片移到就绪栏后标记完成。", 422: "请检查任务字段。"}
            return [code if code in messages else 502, {"detail": messages.get(code, "无法完成看板操作，请刷新核对。")}]
        except (subprocess.SubprocessError, OSError, ValueError, TypeError):
            self._end()
            return [503, {"detail": "看板暂时未返回结果，请刷新核对。"}]
        finally:
            self.lock.release()
