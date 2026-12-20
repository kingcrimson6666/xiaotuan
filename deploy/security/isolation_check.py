"""Synthetic check run inside the candidate runtime's isolation unit."""

import argparse
import errno
import http.client
import json
from pathlib import Path
import socket


def check_namespace():
    interfaces = Path("/proc/self/net/dev").read_text(encoding="ascii").splitlines()[2:]
    if {line.partition(":")[0].strip() for line in interfaces if ":" in line} != {"lo"}:
        raise RuntimeError("The runtime does not have an isolated network namespace")
    for family in (socket.AF_INET, socket.AF_INET6):
        try:
            with socket.socket(family, socket.SOCK_STREAM):
                raise RuntimeError("The runtime can create an internet socket")
        except OSError as error:
            if error.errno not in {errno.EAFNOSUPPORT, errno.EPERM, errno.EACCES}:
                raise


def check_boundary(*, socket_path=Path("/run/personal-agent-stage3/model.sock"),
                   credential_file=Path("/etc/personal-agent-stage3/model.key")):
    check_namespace()
    try:
        with credential_file.open("rb"):
            raise RuntimeError("The runtime can open the proxy credential file")
    except (PermissionError, FileNotFoundError):
        pass

    # This intentionally uses a non-inference route. No external request or model charge occurs.
    conn = http.client.HTTPConnection("localhost", timeout=5)
    try:
        conn.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.sock.settimeout(5)
        conn.sock.connect(str(socket_path))
        conn.request("POST", "/internal/stage3-preflight", body=b"", headers={"Content-Type": "application/json"})
        if conn.getresponse().status != 404:
            raise RuntimeError("The runtime's Unix peer identity was not verified by the relay")
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--namespace-only", action="store_true", help="Check local kernel settings without a relay")
    status = {"private_namespace": True, "internet_sockets_denied": True}
    if parser.parse_args().namespace_only:
        check_namespace()
    else:
        check_boundary()
        status.update(credential_unreadable=True, unix_peer_admitted=True)
    print(json.dumps(status, sort_keys=True))


if __name__ == "__main__":
    main()
