"""Exercise HTTP, real SQLite and Chromium with an isolated, deterministic worker."""
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from engine import Engine
from server import make_server
from store import Store


class Echo:
    def run(self, account, target, submission, text):
        if text == "等待整理":
            time.sleep(3)
        if text == "核对长回复的阅读路径":
            return "第一段答复。\n" * 300 + "全文结束"
        return "已收到：" + text


def main():
    token = secrets.token_urlsafe()
    second = secrets.token_urlsafe()
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "workspace.sqlite")
        engine = Engine(store, Echo(), workers=2)
        server = make_server(("127.0.0.1", 0), store, engine, {"a": token, "b": second}, ROOT / "static")
        http = threading.Thread(target=server.serve_forever, daemon=True)
        engine.start()
        http.start()
        try:
            env = dict(os.environ, PA_TEST_URL=f"http://127.0.0.1:{server.server_port}",
                       PA_TEST_TOKEN=token, PA_SECOND_TOKEN=second, PA_FIXTURE="1")
            subprocess.run(["node", str(Path(__file__).with_name("live.cjs"))], env=env, check=True, timeout=150)
        finally:
            server.shutdown()
            server.server_close()
            http.join()
            engine.stop()


if __name__ == "__main__":
    main()
