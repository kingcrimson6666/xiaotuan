"""Ephemeral loopback fixture for reliability.py. No runtime secrets or RPCs."""
import argparse
import http.client
import json
from pathlib import Path
import sys


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--device", choices=("desk-a", "web-a"), required=True)
    p.add_argument("--expected-account", choices=("synthetic-a",), required=True)
    args = p.parse_args()
    cfg = json.loads(args.config.read_bytes())
    port = int(cfg["fixture_port"])

    def cookie():
        channel = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            channel.request("POST", "/v1/login", json.dumps({"token": cfg["logins"][args.device]}),
                            {"Content-Type": "application/json"})
            response = channel.getresponse()
            assert response.status == 200
            return response.getheader("Set-Cookie").split(";")[0].split("=", 1)[1]
        finally:
            channel.close()

    print(json.dumps(dict(productPort=port, gatewayPort=1, cookie=cookie(),
                          instance_id="fixture", profile_id="fixture", runtime_protocol=1,
                          capabilities=["session-authority-v1"])), flush=True)
    for line in sys.stdin:
        req = json.loads(line)
        if req.get("purpose") != "cookie":
            raise ValueError("this fixture only provides product sessions")
        print(json.dumps({"id": req["id"], "value": cookie()}), flush=True)


if __name__ == "__main__":
    main()
