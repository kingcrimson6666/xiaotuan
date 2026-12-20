"""Fixed stdio client. A provider never receives a shell string, URL, credential or path."""
import os
from pathlib import Path
import selectors
import subprocess
import sys
import tempfile
import time

from .ipc import encode
from .mcp_catalogue import NAME, VERSION, REVISION, LINE, PROVIDERS, available, envelope
from .tool_protocol import strict_loads


class Channel:
    def __init__(self, proc, deadline):
        self.proc = proc
        self.deadline = deadline
        os.set_blocking(proc.stdout.fileno(), False)
        os.set_blocking(proc.stdin.fileno(), False)

    def ready(self, stream, operation):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        with selectors.DefaultSelector() as poll:
            poll.register(stream.fileno(), operation)
            if not poll.select(remaining):
                raise TimeoutError()

    def request(self, method, params, seq=None):
        message = envelope(method=method, params=params)
        if seq is not None:
            message["id"] = seq
        data = memoryview(encode(message))
        if len(data) > LINE:
            raise ValueError()
        while data:
            self.ready(self.proc.stdin, selectors.EVENT_WRITE)
            n = os.write(self.proc.stdin.fileno(), data[:4096])
            if n < 1:
                raise ValueError()
            data = data[n:]
        if seq is None:
            return
        line = bytearray()
        while b"\n" not in line:
            self.ready(self.proc.stdout, selectors.EVENT_READ)
            chunk = os.read(self.proc.stdout.fileno(), 4096)
            if not chunk or len(line) + len(chunk) > 16384:
                raise ValueError()
            line.extend(chunk)
        if not line.endswith(b"\n") or line.count(b"\n") != 1:
            raise ValueError()
        response = strict_loads(bytes(line))
        if (type(response) is not dict or set(response) != {"jsonrpc", "id", "result"}
                or response["jsonrpc"] != "2.0" or type(response["id"]) is not int or response["id"] != seq
                or type(response["result"]) is not dict):
            raise ValueError()
        return response["result"]


def exchange(channel, operation, text):
    name = PROVIDERS[operation]
    hello = channel.request("initialize", {
        "protocolVersion": VERSION, "clientInfo": {"name": "pa-tools", "version": "1.0"},
        "capabilities": {}}, 1)
    if (hello.get("protocolVersion") != VERSION or
            hello.get("serverInfo") != {"name": NAME, "version": REVISION}
            or hello.get("capabilities") != {"tools": {"listChanged": False}}):
        raise ValueError()
    channel.request("notifications/initialized", {})
    if channel.request("tools/list", {}, 2) != {"tools": available()}:
        raise ValueError()
    result = channel.request("tools/call", {"name": name, "arguments": {"text": text}}, 3)
    items = result.get("content")
    if (set(result) != {"content", "isError"} or result["isError"] is not False
            or type(items) is not list or len(items) != 1 or type(items[0]) is not dict
            or set(items[0]) != {"type", "text"} or items[0]["type"] != "text"
            or type(items[0]["text"]) is not str):
        raise ValueError()
    value = strict_loads(items[0]["text"])
    shape = ({"actions", "truncated"} if name == "extract_actions" else
             {"columns", "profile", "duplicates", "rows", "truncated"})
    if type(value) is not dict or set(value) != shape or len(encode(value)) > 6400:
        raise ValueError()
    return {"result": value, "isolation": "linux-seccomp", "provider": NAME, "method": name}


def run(operation, text, timeout=4):
    if (sys.platform != "linux" or os.geteuid() == 0 or operation not in PROVIDERS
            or type(text) is not str or not 1 <= len(text.encode()) <= 1048576):
        raise ValueError()
    with tempfile.TemporaryDirectory() as work:
        command = [sys.executable, "-I", "-B", "-S", "-X", "utf8",
                   str(Path(__file__).with_name("mcp_office.py").resolve())]
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, cwd=work, env={}, close_fds=True,
                              start_new_session=True, bufsize=0) as proc:
            try:
                reply = exchange(Channel(proc, time.monotonic()+timeout), operation, text)
                proc.stdin.close()
                if proc.wait(timeout=1) != 0 or proc.stdout.read(1):
                    raise ValueError()
                return reply
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2)
