"""Second verification at the boundary of each protected desktop resource."""
from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from pathlib import Path

from .native_control import OwnerProof, check, http_target, load_json, project_directories


class SignedOperation:
    """Validate proof again under the worker UID. Never trust caller-supplied paths.

    The relay verifies connection freshness, account and revocation and signs
    nothing. Workers pin a copy of the public cert and independently remember
    accepted mutations across restarts. The ledger never receives the body.
    """
    def __init__(self, public, ledger, handle, *, clock=time.time, project=None):
        self.project=project
        self.public = {k: (v["device"],Path(v["certificate"]).read_bytes())
                       for k,v in public.items()}
        for k,(device,cert) in self.public.items():
            check(OwnerProof(device,cert).fingerprint == public[k]["sha256"])
        self.ledger = ledger
        self.handle = handle
        self.clock = clock

    def _consume(self, signed):
        from contextlib import closing
        identity=hashlib.sha256(signed.encode("utf-8")).hexdigest()
        with closing(sqlite3.connect(self.ledger, timeout=2)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS accepted(hash TEXT PRIMARY KEY, at INTEGER)")
            db.execute("DELETE FROM accepted WHERE at < ?",(int(self.clock())-180,))
            check(db.execute("INSERT OR IGNORE INTO accepted VALUES(?,?)",
                             (identity,int(self.clock()))).rowcount==1)

    def __call__(self, envelope):
        try:
            check(type(envelope) is dict and set(envelope)=={"account","device","proof"})
            account, device = envelope["account"], envelope["device"]
            expected,cert = self.public[account]
            check(device==expected)
            raw = envelope["proof"]
            data = load_json(raw["signed"])
            check(isinstance(data,list) and len(data)==7 and isinstance(data[1],str)
                  and re.fullmatch("[A-Za-z0-9_-]{43}",data[1]))
            guard = OwnerProof(expected,cert,clock=self.clock)
            guard.nonce = data[1]
            kind,req=guard.verify(raw,device)
            if kind=="rpc" and self.project is not None:
                paths=project_directories(req)
                check(bool(paths))
                self._consume(raw["signed"])
                return self.project(paths)
            check(kind=="http")
            path,query,body,requires_confirmation=http_target(req)
            if requires_confirmation:
                self._consume(raw["signed"])
            return self.handle(req["verb"],path,query,body)
        except (TypeError,ValueError,KeyError,IndexError,sqlite3.Error,OSError,OverflowError):
            return [403,{"detail":"安全区未授权此操作，或该操作已经处理过"}]


def load_pins(path):
    from deploy.native_desktop_session import read_config
    data=read_config(path)
    entries={e["account"]:e for e in data["owners"]}
    check(len(entries)==len(data["owners"])==1)
    return entries
