"""Private cloud connector. Only an authenticated authority can request this single action."""
import argparse
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import threading
from urllib.parse import parse_qs, urlsplit

from .contracts import identifier, SecurityError
from .outlook import CALLBACK_PATH, CALLBACK_PORT, Outlook
from .peer_rpc import call,run


def dispatch(adapter, request, *, enrollment=False):
    keys=set(request)
    op=request.get("operation")
    if op=="status" and keys=={"operation","account"}:
        return adapter.public(request["account"])
    if op=="receipt" and keys=={"operation","execution"}:
        return adapter.receipt(identifier(request["execution"]))
    if op=="submit" and keys=={"operation","execution","ticket","blob"}:
        blob=base64.b64decode(request["blob"],validate=True)
        return adapter.submit(identifier(request["execution"]),request["ticket"],blob)
    if enrollment:
        if op=="begin" and keys=={"operation","account","device"}:
            return adapter.begin(request["account"],request["device"])
        if op=="revoke" and keys=={"operation","account"}:
            return adapter.revoke(request["account"])
        if op=="renew" and keys=={"operation","account","ref"}:
            return adapter.renew(request["account"],request["ref"])
    raise SecurityError(403,"凭据接口不可用")


class Client:
    def __init__(self,path):
        self.path=path
    def public(self,account):
        status=call(self.path,{"operation":"status","account":account},timeout=0.75)
        if not isinstance(status,dict):
            raise SecurityError(503,"连接器不可用")
        return status
    def begin(self,account,device):
        return call(self.path,{"operation":"begin","account":account,"device":device})
    def revoke(self,account):
        return call(self.path,{"operation":"revoke","account":account})
    def renew(self,account,ref):
        return call(self.path,{"operation":"renew","account":account,"ref":ref},timeout=48)
    def submit(self,execution,ticket,blob):
        return call(self.path,{"operation":"submit","execution":execution,"ticket":ticket,
                               "blob":base64.b64encode(blob).decode("ascii")},timeout=80)
    def receipt(self,execution):
        return call(self.path,{"operation":"receipt","execution":execution})


def callback_server(vault,port=CALLBACK_PORT):
    class Server(ThreadingHTTPServer):
        daemon_threads=True
        def handle_error(self,*args):
            pass
    class Callback(BaseHTTPRequestHandler):
        timeout=6
        def log_message(self,*args):
            pass
        def do_GET(self):
            good=False
            try:
                url=urlsplit(self.path)
                if (self.headers.get_all("Host")!=["localhost:"+str(self.server.server_port)]
                        or url.scheme or url.netloc or url.fragment or len(self.path)>12500):
                    raise ValueError()
                if url.path=="/pa/outlook/done" and not url.query:
                    return self.show(True)
                if url.path!=CALLBACK_PATH:
                    raise ValueError()
                args=parse_qs(url.query,strict_parsing=True,max_num_fields=6,keep_blank_values=True)
                if (not set(args)<={"code","state","session_state","client_info","iss"}
                        or any(len(val)!=1 for val in args.values())):
                    raise ValueError()
                if "iss" in args:
                    from .outlook import ISSUER
                    if args["iss"]!=[ISSUER]:
                        raise ValueError()
                vault.callback(args["state"][0],args["code"][0])
                good=True
            except Exception:
                pass
            if good:
                self.send_response(303)
                self.send_header("Location","/pa/outlook/done")
                self.secure()
                self.end_headers()
            else:
                self.show(False)
        def secure(self):
            self.send_header("Referrer-Policy","no-referrer")
            self.send_header("Cache-Control","no-store")
            self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("Content-Security-Policy","default-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        def show(self,good):
            msg=("已处理测试邮箱授权。请回到审批与活动核对连接状态。尚未发送邮件。" if good else
                 "未完成登录。请从审批与活动重新连接已登记的个人测试邮箱。")
            data=("<!doctype html><html lang=zh-CN><meta charset=utf-8><title>Personal Agent</title><h2>"
                  +msg+"</h2></html>").encode()
            self.send_response(200 if good else 400)
            self.secure()
            self.send_header("Content-Type","text/html;charset=utf-8")
            self.send_header("Content-Length",str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    return Server(("127.0.0.1",port),Callback)


def configure(state,credentials,checkpoint):
    """Use only the private systemd state and an explicitly provisioned identity."""
    from .grant_vault import Vault
    from .tool_protocol import strict_loads
    import stat

    def private(path,directory):
        info=path.lstat()
        correct=stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink==1
        if (not correct or info.st_uid!=os.geteuid() or info.st_mode&0o077 or not path.is_absolute()
                or path.resolve(strict=True)!=path):
            raise ValueError("connector state must be a private directory and owned regular files")

    private(state,True)
    private(checkpoint,True)
    if state==checkpoint or state in checkpoint.parents or checkpoint in state.parents:
        raise ValueError("independent checkpoint directory required")
    config=strict_loads((credentials/"config").read_bytes())
    if (type(config) is not dict or set(config)!={"account","client_id","mailbox","allow_send"}
            or type(config["allow_send"]) is not bool):
        raise ValueError("invalid connector configuration")
    files=(state/"grant.db",state/"consumed.db",checkpoint/"checkpoint.db")
    present=0
    for path in files:
        try:
            private(path,False)
        except FileNotFoundError:
            continue
        if path.stat().st_size==0:
            raise ValueError("empty credential state")
        present+=1
    # Do not create an empty journal when an operator accidentally selects the
    # wrong state directory during a rollout with the real connector enabled.
    if present not in (0,len(files)) or (not present and config["allow_send"]):
        raise ValueError("an intact trial credential store and journal are required")
    return Vault(state,(credentials/"key").read_bytes(),config["account"],config["mailbox"],
                 Outlook(config["client_id"]),allow_send=config["allow_send"],checkpoint=checkpoint)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--authority-uid",type=int,required=True)
    parser.add_argument("--authority-gid",type=int,required=True)
    parser.add_argument("--socket",type=Path,required=True)
    parser.add_argument("--state",type=Path,required=True)
    parser.add_argument("--checkpoint-dir",type=Path,required=True)
    args=parser.parse_args()
    os.umask(0o077)
    creds=Path(os.environ["CREDENTIALS_DIRECTORY"])
    if (os.geteuid()==0 or min(args.authority_gid,args.authority_uid)<=0
            or args.authority_uid==os.geteuid() or not args.socket.is_absolute()):
        raise SystemExit("separate authority and credential owners required")
    try:
        vault=configure(args.state,creds,args.checkpoint_dir)
    except Exception:
        raise SystemExit("credential owner preflight failed") from None
    with callback_server(vault) as http:
        threading.Thread(target=http.serve_forever,daemon=True).start()
        try:
            run(args.socket,{args.authority_uid},args.authority_gid,
                lambda req: dispatch(vault,req,enrollment=True))
        finally:
            http.shutdown()


if __name__=="__main__":
    main()
