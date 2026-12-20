"""Two disjoint peer checks: sources supply read-only HTML, authority supplies exact forms."""
import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import threading

from .browser import Browser,Form,read_adapter,RPC_LIMIT
from .grant_server import dispatch
from .peer_rpc import serve
from .sources import catalogue


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--authority-uid",type=int,required=True)
    p.add_argument("--source-uid",type=int,required=True)
    p.add_argument("--socket-gid",type=int,required=True)
    p.add_argument("--read-socket",type=Path,required=True)
    p.add_argument("--form-socket",type=Path,required=True)
    p.add_argument("--catalogue",type=Path,required=True)
    p.add_argument("--state",type=Path,required=True)
    p.add_argument("--account",required=True)
    p.add_argument("--check-renderer",action="store_true")
    a=p.parse_args()
    uids={os.geteuid(),a.authority_uid,a.source_uid}
    if min(*uids,a.socket_gid)<=0 or len(uids)!=3 or not all(v.is_absolute() for v in
            (a.state,a.read_socket,a.form_socket,a.catalogue)):
        p.error("distinct system identities required")
    os.umask(0o077)
    browser=Browser(a.account,"/opt/pw/playwright/driver/node","/opt/pw/playwright/driver/package",
                    "/usr/lib/chromium/chromium")
    if a.check_renderer:
        # Exercise an offline, scripted page in a throwaway profile before
        # accepting requests. No extra public source or user data is exposed.
        from types import SimpleNamespace
        from .browser_contract import TRIAL_URL,TRIAL_DOC
        browser.read(SimpleNamespace(mode="browser",url=TRIAL_URL),TRIAL_DOC)
    sources=catalogue(a.catalogue)
    form=Form(a.state,browser)
    with ExitStack() as stack:
        reader=stack.enter_context(serve(a.read_socket,{a.source_uid},
                         lambda req:read_adapter(sources,browser,req),limit=RPC_LIMIT,parallel=1))
        submit=stack.enter_context(serve(a.form_socket,{a.authority_uid},lambda req:dispatch(form,req)))
        for path in (a.read_socket,a.form_socket):
            os.chown(path,-1,a.socket_gid)
            os.chmod(path,0o660)
        threading.Thread(target=reader.serve_forever,daemon=True).start()
        stack.callback(reader.shutdown)
        submit.serve_forever()


if __name__=="__main__":
    main()
