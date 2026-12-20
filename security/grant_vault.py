"""The per-account credential owner. Tokens never cross the public adapter boundary."""
import hmac
import os
from pathlib import Path
import threading
import time
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .contracts import canonical_json, fingerprint, SecurityError, identifier
from .outlook import email_address, require
from .grant_history import GrantHistory
from .tool_protocol import strict_loads

from .deliveries import GRAPH, VERSION


class Vault:
    """Separate durable consumption/revocation journal is excluded from product rollbacks."""
    def __init__(self, directory, key, account, address, provider, *, allow_send=False, clock=time.time, checkpoint=None):
        self.directory=Path(directory)
        self.account=identifier(account)
        self.address=email_address(address)
        self.provider=provider
        self.clock=clock
        self.allow_send=allow_send is True
        require(len(key)==32,"邮箱凭据需要独立的 256 位密钥")
        self._key=AESGCM(key)
        self._lock=threading.RLock()
        self._attempt=None
        self._busy=False
        self._base=fingerprint([account,self.address,provider.client_id,VERSION])
        self._history=GrantHistory(self.directory,Path(checkpoint) if checkpoint else self.directory,self._base)

    def _check(self, account):
        require(account==self.account,"此账号不能使用该测试邮箱")

    def begin(self, account, device):
        self._check(account)
        with self._lock:
            self._current()  # Verify the retained history before beginning a new grant.
            url,attempt=self.provider.begin()
            self._attempt=dict(attempt,device=identifier(device))
            return {"url":url,"expires":attempt["expires"]}

    def _revoke(self, ref):
        with self._history.open(write=True) as db:
            db.execute("INSERT OR IGNORE INTO revocations VALUES(?,?)",(ref,self.clock()))
            db.execute("DELETE FROM secrets.credentials WHERE ref=?",(ref,))

    def _current(self):
        with self._history.open() as db:
            row=db.execute("SELECT ref,encrypted FROM secrets.credentials WHERE binding=?",(self._base,)).fetchone()
            if row and not db.execute("SELECT 1 FROM revocations WHERE ref=?",(row[0],)).fetchone():
                return row
        return None

    def _save(self, ref, tokens, key=None):
        nonce=os.urandom(12)
        enc=(key or self._key).encrypt(nonce,canonical_json(tokens).encode(),(self._base+ref).encode())
        with self._history.open(write=True) as db:
            db.execute("INSERT OR REPLACE INTO secrets.credentials VALUES(?,?,?)",(self._base,ref,nonce+enc))

    def _get(self, ref):
        row=self._current()
        require(row and row[0]==ref,"邮箱授权已变更或撤销")
        try:
            data=row[1]
            tokens=strict_loads(self._key.decrypt(data[:12],data[12:],(self._base+ref).encode()))
            require(tokens["address"]==self.address)
            return tokens
        except Exception:
            raise SecurityError(503,"凭据校验失败，已停止使用") from None

    def rekey(self, new_key):
        """Offline rotation. Call under the owner identity, never through the IPC service."""
        with self._lock:
            require(len(new_key)==32)
            key=AESGCM(new_key)
            row=self._current()
            if row:
                self._save(row[0],self._get(row[0]),key)
            self._key=key

    def callback(self, state, code):
        with self._lock:
            attempt=self._attempt
            require(attempt and self.clock()<attempt["expires"] and type(state) is str and state.isascii()
                    and hmac.compare_digest(attempt["state"],state),"登录已过期或授权请求不匹配")
            self._attempt=None
            require(not self._busy)
            self._current()
            tokens=self.provider.exchange(attempt,code)
            require(tokens["address"]==self.address,"授权账号与指定测试邮箱不符")
            # Email is mutable, so subsequent grants must match the issuer-bound subject too.
            subject=fingerprint([self.provider.client_id,tokens["subject"]])
            with self._history.open(write=True) as db:
                db.execute("INSERT OR IGNORE INTO identities VALUES(?,?)",(self._base,subject))
                require(db.execute("SELECT subject_hash FROM identities WHERE binding=?",(self._base,)).fetchone()[0]
                        ==subject,"测试账号身份发生变化")
            old=self._current()
            if old:
                self._revoke(old[0])
            ref=uuid4().hex
            self._save(ref,tokens)
            return {"linked":True}

    def public(self, account):
        self._check(account)
        with self._lock:
            row=self._current()
            # A new consent rotates the grant, never the one-send trial limit.
            with self._history.open() as db:
                used=db.execute("SELECT 1 FROM attempts LIMIT 1").fetchone() is not None
            return {"linked":bool(row),"ref":row[0] if row else None,"address":self.address if row else None,
                    "can_send":bool(self.allow_send and row and not used),"consumed":used}

    def revoke(self, account):
        self._check(account)
        with self._lock:
            self._attempt=None
            row=self._current()
            if row:
                self._revoke(row[0])
            return {"linked":False}

    def renew(self, account, ref):
        self._check(account)
        with self._lock:
            tokens=self._get(ref)
            updated=self.provider.refresh(tokens)
            require(updated["address"]==self.address and updated["subject"]==tokens["subject"])
            self._save(ref,updated)
            return {"renewed":True}

    def submit(self, execution, ticket, attachment):
        from .deliveries import check_ticket
        # This method is reachable only by the peer-authenticated authority.
        with self._lock:
            self._check(ticket["account"])
            require(self.allow_send,"真实外发开关未开启")
            require(not self._busy,"正在处理另一项操作")
            intent=check_ticket(execution,ticket,attachment,self.clock(),GRAPH)
            ref=intent["credential_ref"]
            require(intent["recipient"]==self.address==intent["sender_address"])
            tokens=self._get(ref)
            with self._history.open() as db:
                old=db.execute("SELECT execution,accepted,digest,ref FROM attempts LIMIT 1").fetchone()
            if old:
                require(old[0]==execution and old[2]==ticket["digest"] and old[3]==ref,"本轮邮件试用已使用")
                return execution if old[1] else None
            # Preflight refresh cannot send. A timeout here leaves the send permit unconsumed.
            if tokens["expires"]<=self.clock()+120:
                self.renew(self.account,ref)
                tokens=self._get(ref)
            check_ticket(execution,ticket,attachment,self.clock(),GRAPH)
            with self._history.open(write=True) as db:
                db.execute("INSERT INTO attempts(execution,ref,digest,started) VALUES(?,?,?,?)",
                           (execution,ref,ticket["digest"],self.clock()))
            # Consumption is durable before the only external side effect.
            self._busy=True
            try:
                try:
                    accepted=self.provider.submit_self(tokens,intent,attachment)
                except Exception:
                    return None
                if accepted is True:
                    with self._history.open(write=True) as db:
                        db.execute("UPDATE attempts SET accepted=1 WHERE execution=?",(execution,))
                    return execution
                return None
            finally:
                self._busy=False

    def receipt(self, execution):
        with self._history.open() as db:
            row=db.execute("SELECT accepted FROM attempts WHERE execution=?",(execution,)).fetchone()
            return execution if row and row[0] else None
