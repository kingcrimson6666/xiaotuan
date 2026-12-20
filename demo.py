"""Run the real workspace on loopback with temporary data and scripted replies."""
import argparse
from contextlib import contextmanager
import http.cookiejar
import json
from pathlib import Path
import secrets
import tempfile
import threading
import time
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

from assistant.service import Assistant
from demo_tasks import Replies, TWO, plan
from engine import Engine
from server import make_server
from store import Store


@contextmanager
def workspace():
    account = "demo"
    token = secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory(prefix="xt-demo-") as tmp:
        store = Store(Path(tmp) / "demo.sqlite")
        Assistant(store, [account])
        engine = Engine(store, Replies(), router=plan, workers=2)
        assets = Path(__file__).resolve().parent / "static"
        with make_server(("127.0.0.1", 0), store, engine, {account: token}, assets) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            engine.start()
            thread.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}", token
            finally:
                server.shutdown()
                thread.join()
                engine.stop()


def check(url, token):
    browser = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = Request(f"{url}/v1/{path}", data=data, headers={"Content-Type": "application/json"})
        with browser.open(request, timeout=10) as response:
            return json.load(response)

    def finish(key, message, count):
        call("requests", {"client_request_id": key, "text": message, "entry_id": main})
        end = time.monotonic() + 20
        while time.monotonic() < end:
            jobs = call("requests/" + key)["dispatches"]
            if len(jobs) == count and all(job["status"] == "completed" for job in jobs):
                return [job["target_id"] for job in jobs]
            time.sleep(0.1)
        raise TimeoutError(f"Demo step {key} did not complete")

    call("login", {"token": token})
    main = call("workspace/open", {})["main_id"]
    targets = finish("pair", TWO, 2)
    if len(set(targets)) != 2 or main in targets:
        raise RuntimeError("Independent tasks did not get independent destinations")
    review, = finish("follow", "给评审加一条风险检查", 1)
    threads = {row["id"]: row for row in call("workspace/open", {})["conversations"]}
    if review not in targets or threads[review]["title"] != "明天的评审提纲":
        raise RuntimeError("Follow-up went to the wrong conversation")
    if not all(threads[target]["unread"] for target in targets):
        raise RuntimeError("Missing unread notification")
    print("PASS · 两个独立话题、追问归属、未读结果均已核对。使用模拟回复。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="execute an isolated HTTP check, then stop")
    options = parser.parse_args()
    try:
        with workspace() as (url, token):
            if options.check:
                check(url, token)
                return
            print("小团本地演示 · 使用脚本回复，不会调用模型。请只输入虚构数据。")
            print(f"浏览器打开 {url}")
            print(f"粘贴临时登录令牌 {token}")
            print(f"第一条消息　{TWO}")
            print("第二条消息　给评审加一条风险检查")
            print("按 Ctrl+C 退出并清理临时工作区。", flush=True)
            threading.Event().wait()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
