"""Controlled receiving end, separated from the approval database. Cannot make external requests."""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3
import time

from .contracts import identifier
from .deliveries import CAPTURE,check_ticket
from .grant_server import dispatch
from .peer_rpc import run
from .tool_jobs import require


class Capture:
    def __init__(self,path,account,*,clock=time.time):
        self.path=path
        self.account=identifier(account)
        self.clock=clock
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("""CREATE TABLE IF NOT EXISTS receipts(
                execution TEXT PRIMARY KEY,digest TEXT NOT NULL,sha TEXT NOT NULL,received REAL NOT NULL)""")

    def public(self,account):
        require(self.account==account,403,"未启用站内演练")
        return {"linked":True,"ref":"capture-v1","address":"test@receipt.invalid","can_send":True}

    def submit(self,execution,ticket,blob):
        p=self.public(ticket["account"])
        intent=check_ticket(execution,ticket,blob,self.clock(),CAPTURE)
        require((intent["recipient"],intent["sender_address"],intent["credential_ref"])==
                (p["address"],p["address"],p["ref"]),409,"演练目标已变更")
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("INSERT OR IGNORE INTO receipts VALUES(?,?,?,?)",
                       (execution,ticket["digest"],intent["report_sha"],self.clock()))
            require(db.execute("SELECT 1 FROM receipts WHERE execution=? AND digest=?",
                               (execution,ticket["digest"])).fetchone(),409,"执行内容发生变化")
        return execution

    def receipt(self, execution):
        with closing(sqlite3.connect(self.path)) as db:
            return execution if db.execute("SELECT 1 FROM receipts WHERE execution=?",(execution,)).fetchone() else None


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--socket",type=Path,required=True)
    parser.add_argument("--db",type=Path,required=True)
    parser.add_argument("--account",required=True)
    parser.add_argument("--authority-uid",type=int,required=True)
    parser.add_argument("--authority-gid",type=int,required=True)
    args=parser.parse_args()
    capture=Capture(args.db,args.account)
    run(args.socket,{args.authority_uid},args.authority_gid,lambda req:dispatch(capture,req))


if __name__=="__main__":
    main()
