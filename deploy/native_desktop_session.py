"""SSH stdio control for one Desktop, running as the product service account."""
import argparse
import http.cookiejar
import json
import os
from pathlib import Path
import re
import stat
import sys
import urllib.request
from urllib.parse import urlsplit


def credential_for(config, device_id):
    protection = config.get("security", {})
    if protection.get("enabled") is not True:
        if device_id is not None:
            raise RuntimeError("本服务未启用设备授权")
        return "owner", config["accounts"]["owner"]["token"]
    if not device_id:
        raise RuntimeError("安全模式需要独立设备授权")
    rows = [row for row in protection.get("device_tokens", []) if row["device_id"] == device_id]
    if len(rows) != 1 or rows[0]["account"] not in config["accounts"]:
        raise RuntimeError("未登记的设备")
    return rows[0]["account"], rows[0]["token"]


def relay_port_for(config, account, direct_port):
    protection = config.get("security", {})
    if protection.get("enabled") is not True:
        return direct_port
    route = protection.get("native_relays", {}).get(account, {})
    port = route.get("port")
    if type(port) is not int or not 1024 <= port <= 65535 or port == direct_port or not route.get("registration_socket"):
        raise RuntimeError("安全模式需要受控原生中继")
    return port


def login(config, token=None):
    jar = http.cookiejar.CookieJar()
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))
    url = f"http://127.0.0.1:{int(config.get('port', 18741))}/v1/login"
    data = json.dumps({"token": token if token is not None else credential_for(config, None)[1]}).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with client.open(req, timeout=8):
        cookie, = [c for c in jar if c.name == "pa_session"]
    return cookie.value


def discover(home, *, timeout=2.0):
    from hermes_cli.gateway_runtime import attachable, discover_gateway_endpoint
    result = discover_gateway_endpoint(home, timeout=timeout)
    if not attachable(result):
        problem = RuntimeError("Gateway unavailable")
        problem.control_state = getattr(result, "reason_code", None) or getattr(result, "state", "unavailable")
        raise problem
    endpoint = result.endpoint
    url = urlsplit(endpoint.api_origin)
    if (url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port
            or endpoint.api_origin != f"http://127.0.0.1:{url.port}"
            or endpoint.profile_id != str(home) or endpoint.runtime_protocol != 1
            or "session-authority-v1" not in endpoint.capabilities):
        raise RuntimeError("Unexpected gateway endpoint")
    return endpoint, url.port


def emit(value):
    print(json.dumps(value, separators=(",", ":")), flush=True)


def read_config(path):
    if path is None:
        return json.loads(Path("/etc/personal-agent/server.json").read_text())
    if not path.is_absolute():
        raise RuntimeError("候选配置需要绝对路径")
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags), encoding="utf-8") as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or metadata.st_mode & 0o022:
            raise PermissionError("候选配置需要由 root 维护")
        return json.load(stream)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--describe", action="store_true")
    parser.add_argument("--config", type=Path, help="由受限 SSH 命令固定的候选配置路径")
    parser.add_argument("--device", help="由此设备的受限 SSH 命令固定")
    parser.add_argument("--expected-account", help="云电脑绑定的账号，必须和设备登记一致")
    args = parser.parse_args()
    config = read_config(args.config)
    account, login_token = credential_for(config, args.device)
    if args.expected_account is not None and (not args.device or args.expected_account != account):
        raise RuntimeError("设备与云电脑的绑定账号不匹配")
    settings = config["accounts"][account]
    gateway = None
    if args.device is None:
        home = Path(settings["hermes_home"]).resolve(strict=True)
        os.environ["HERMES_HOME"] = str(home)
        endpoint, port = discover(home)
        descriptor = {"profile_id": endpoint.profile_id, "instance_id": endpoint.instance_id,
                      "runtime_protocol": 1, "capabilities": sorted(endpoint.capabilities),
                      "authority_epoch": endpoint.authority_epoch}
    else:
        from security.gateway_transport import PrivateGateway
        from security.ipc import AuthorityClient

        authority = AuthorityClient(config["security"]["socket"])
        gateway = PrivateGateway(settings)
        descriptor = gateway.request("describe")
        port = descriptor["gatewayPort"]
    descriptor.update(gatewayPort=relay_port_for(config, account, port),
                      productPort=int(config.get("port", 18741)))
    if args.describe:
        emit(descriptor)
        return
    emit(dict(descriptor, cookie=login(config, login_token)))
    while line := sys.stdin.buffer.readline(4097):
        if len(line) > 4096 or not line.endswith(b"\n"):
            return
        request = json.loads(line)
        request_id = request["id"]
        if type(request_id) is not int:
            return
        stage = "helper"
        try:
            if request["purpose"] == "cookie":
                value = login(config, login_token)
            else:
                purpose = request["purpose"]
                if purpose not in {"interactive", "native-http", "native-profile-create", "native-profile-registry"}:
                    raise ValueError()
                profile = request["profile"]
                if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", profile):
                    raise ValueError()
                if gateway is not None:
                    from security.native_relay import register_native_ticket

                    stage = "authority"
                    if profile != "default" or authority.device_active(account, args.device) is not True:
                        raise PermissionError()
                    stage = "mint"
                    value = gateway.request("mint", purpose=purpose, instance_id=descriptor["instance_id"])
                    stage = "registration"
                    register_native_ticket(config["security"]["native_relays"][account]["registration_socket"],
                                           value, account, args.device)
                else:
                    from hermes_cli.gateway_client import _session_ticket

                    profile_home = home if profile == "default" else (home / "profiles" / profile).resolve(strict=True)
                    target, target_port = discover(profile_home)
                    if target.instance_id != endpoint.instance_id or target_port != port:
                        emit({"id": request_id, "error": "owner_changed"})
                        continue
                    value = _session_ticket(profile_home, target, purpose=purpose,
                                            scope="host" if purpose == "interactive" else None)
            emit({"id": request_id, "value": value})
        except Exception as exc:
            result = {"id": request_id, "error": "unavailable"}
            if request.get("purpose") == "native-http":
                if isinstance(exc, PermissionError):
                    result["error"] = "denied"
                else:
                    result["stage"] = stage
            emit(result)


if __name__ == "__main__":
    main()
