"""An explicitly selected Linux service, one unprivileged UID per boundary."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from .native_grant import load_pins, SignedOperation
from .peer_rpc import run, serve


def allow_runtime(path,uid):
    """Use a named socket ACL instead of granting either account the other's group."""
    import struct
    if type(uid) is not int or uid<=0 or uid==os.geteuid():
        raise ValueError("Separate runtime required")
    entries=((1,6,-1),(2,6,uid),(4,0,-1),(16,6,-1),(32,0,-1))
    value=struct.pack("<I",2)+b"".join(struct.pack("<HHI",tag,flags,n & 0xffffffff)
                                      for tag,flags,n in entries)
    os.setxattr(path,"system.posix_acl_access",value)


def workspace_handler(workspace,ptr,uid,settings):
    import threading
    from .native_requests import AgentRequests
    ptr.parent.mkdir(mode=0o711,exist_ok=True)
    ptr.parent.chmod(0o711)
    requests=AgentRequests(workspace,settings)
    server=serve(ptr,{uid},requests.propose,limit=65536,parallel=8)
    allow_runtime(ptr,uid)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    def handle(verb,path,query,body):
        if path.startswith("native/requests"):
            return requests.control(verb,path,body)
        return workspace(verb,path,query,body)
    return handle


def main():
    cli=argparse.ArgumentParser()
    cli.add_argument("--zone",choices=["workspace","settings","channels","skills"],required=True)
    cli.add_argument("--owner-uid",type=int,required=True)
    cli.add_argument("--group",type=int,required=True)
    cli.add_argument("--socket",type=Path,required=True)
    cli.add_argument("--config",type=Path,required=True)
    cli.add_argument("--state",type=Path,required=True)
    cli.add_argument("--runtime-uid",type=int)
    cli.add_argument("--runtime-socket",type=Path,default=Path("/run/xt-owner-bridge/service/agent.sock"))
    cli.add_argument("--settings",type=Path,default=Path("/run/xt-owner-settings-view/options.json"))
    args=cli.parse_args()
    state=args.state
    if not state.is_absolute() or state.stat().st_uid!=os.geteuid() or state.stat().st_mode & 0o077:
        raise SystemExit("Private state directory required")
    os.umask(0o077)
    project=None
    if args.zone=="settings":
        from .native_settings import Settings
        handler=Settings(state)
    elif args.zone=="workspace":
        from .native_files import Workspace
        handler=Workspace(state)
        project=handler.project
        if args.runtime_uid is not None:
            if args.runtime_uid==args.owner_uid or not args.settings.is_file():
                raise SystemExit("Separate runtime and managed settings required")
            if not args.runtime_socket.is_absolute() or args.runtime_socket==args.socket:
                raise SystemExit("Separate runtime socket required")
            handler=workspace_handler(handler,args.runtime_socket,
                                      args.runtime_uid,args.settings)
    else:
        raise SystemExit("Service is not installed")
    grant=SignedOperation(load_pins(args.config),state/"changes.db",handler,project=project)
    run(args.socket,{args.owner_uid},args.group,grant,limit=3300000,parallel=4)


if __name__=="__main__":
    main()
