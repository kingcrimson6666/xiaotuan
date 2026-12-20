"""Mint one Personal Agent session on the SSH host, then keep its forwarding channel alive."""
import http.cookiejar
import json
from pathlib import Path
import sys
import urllib.request


def main():
    config = json.loads(Path("/etc/personal-agent/server.json").read_text())
    account = config["accounts"]["owner"]
    jar = http.cookiejar.CookieJar()
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))
    request = urllib.request.Request("http://127.0.0.1:18741/v1/login",
        data=json.dumps({"token": account["token"]}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with client.open(request, timeout=8):
        cookie, = [item for item in jar if item.name == "pa_session"]
    print(cookie.value, flush=True)
    sys.stdin.buffer.read()


if __name__ == "__main__":
    main()
