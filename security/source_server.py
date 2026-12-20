"""One fixed-purpose Unix endpoint for single-user public reference retrieval."""
import argparse
import os
from pathlib import Path
import socket
import socketserver
import struct

from .contracts import SecurityError
from .ipc import encode
from .sources import catalogue,SourceReader
from .tool_protocol import strict_loads


def serve(path,uid,reader):
    class Server(socketserver.UnixStreamServer):
        def verify_request(self,conn,_):
            return struct.unpack("3i",conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]==uid
    class Handler(socketserver.StreamRequestHandler):
        timeout=4
        def handle(self):
            try:
                data=self.rfile.readline(513)
                if not data.endswith(b"\n") or len(data)>512:
                    return
                q=strict_loads(data)
                if (not isinstance(q,dict) or set(q) not in ({"source","digest"},{"source","digest","url"}) or
                    not all(type(v) is str for v in q.values())):
                    return
                self.wfile.write(encode(reader(q["source"],q["digest"],q.get("url"))))
            except (SecurityError,OSError,ValueError):
                return
    return Server(str(path),Handler)


def admitted_renderer(client, before_render):
    """Allow a host to defer renderer admission, without access to page data."""
    if before_render is None:
        return client
    def render(source, blob):
        before_render()
        return client(source, blob)
    return render


def main(*,before_render=None):
    p=argparse.ArgumentParser()
    p.add_argument("--catalogue",type=Path,required=True)
    p.add_argument("--browser-socket",type=Path)
    p.add_argument("--egress-socket",type=Path)
    p.add_argument("--socket",type=Path,required=True)
    p.add_argument("--authority-uid",type=int,required=True)
    p.add_argument("--authority-gid",type=int,required=True)
    a=p.parse_args()
    if (os.geteuid() in (0,a.authority_uid) or min(a.authority_uid,a.authority_gid)<=0
            or not a.socket.is_absolute()):
        p.error("separate unprivileged identities required")
    os.umask(0o077)
    browser=None
    if a.browser_socket:
        from .browser import BrowserClient
        if not a.browser_socket.is_absolute():
            p.error("absolute browser path required")
        browser=admitted_renderer(BrowserClient(a.browser_socket),before_render)
    channel=None
    if a.egress_socket:
        from .egress import PageChannel
        if not a.egress_socket.is_absolute():
            p.error("absolute egress path required")
        channel=PageChannel(a.egress_socket)
    reader=SourceReader(catalogue(a.catalogue),browser=browser,channel=channel)
    with serve(a.socket,a.authority_uid,reader) as server:
        os.chown(a.socket,-1,a.authority_gid)
        os.chmod(a.socket,0o660)
        try:
            server.serve_forever()
        finally:
            a.socket.unlink(missing_ok=True)


if __name__=="__main__":
    main()
