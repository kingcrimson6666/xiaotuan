"""Generated credentials, injected IdP and capture sink only. No network except loopback."""
import base64
import concurrent.futures
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import time
import unittest
from urllib.parse import parse_qs, urlsplit, urlencode
from uuid import uuid4

from security.contracts import SecurityError
from security.deliveries import GRAPH
from security.service import SecurityService
from security.outlook import Outlook, TENANT, ISSUER, REDIRECT, SCOPE, CALLBACK_PATH, challenge, _request
from security.grant_server import callback_server,dispatch


class FakeIssuer:
    def __init__(self,key):
        self.private=key
        self.app=str(uuid4())
        self.nonce=""
        self.address="synthetic-pa@outlook.com"
        self.subject="test-account-1"
        self.sends=[]
        self.renewals=0
        self.disconnect=False
        self.extra=""
        self.token_marker="private-test-marker-"+secrets.token_hex(12)
        self.aud=self.app
        self.scope="Mail.Send openid email"

    def __call__(self,op,data=None,bearer=None):
        import jwt
        if op=="keys":
            key=json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.private.public_key()))
            return {"keys":[dict(key,use="sig",kid="one",issuer=ISSUER)]}
        if op=="token":
            values=parse_qs(data.decode())
            assert values["client_id"]==[self.app] and values["scope"]==[SCOPE]
            if values["grant_type"]==["authorization_code"]:
                assert values["redirect_uri"]==[REDIRECT] and challenge(values["code_verifier"][0])==self.challenge
            else:
                assert values["refresh_token"][0]==self.token_marker+"R"+str(self.renewals)
                self.renewals+=1
            now=int(time.time())
            id_token=jwt.encode(dict(iss=ISSUER,sub=self.subject,tid=TENANT,nbf=now-5,iat=now-5,
                                     exp=now+900,aud=self.aud,email=self.address,nonce=self.nonce),
                                self.private,algorithm="RS256",headers={"kid":"one"})
            return {"id_token":id_token,"scope":self.scope,"token_type":"Bearer","expires_in":1800,
                    "access_token":self.token_marker+"A"+str(self.renewals),
                    "refresh_token":self.token_marker+"R"+str(self.renewals)}
        assert op=="send" and bearer==self.token_marker+"A"+str(self.renewals)
        self.sends.append(json.loads(data))
        if self.disconnect:
            raise TimeoutError("response lost")
        return True


def report(s, text="本周完成 18 项"):
    raw="本周项目任务".encode()
    w=s.tools
    f=w.upload("a","desk",dict(id=uuid4().hex,name="进度.md",offset=0,size=len(raw),
                              data=base64.b64encode(raw).decode("ascii")))
    key=w.prepare("a","desk",uuid4().hex,{"file_id":f["id"]},"main","整理报告")
    w.start("a",key,"sid","attempt","child")
    w.invoke("a","sid","pa_read_file",{"offset":0})
    out=w.invoke("a","sid","pa_create_report",{"name":"进展.md","text":text})
    w.finish("a",key,"attempt")
    return out


class OutlookFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
        cls.key=generate_private_key(public_exponent=65537,key_size=2048)

    def setUp(self):
        from security.grant_vault import Vault
        self.t=tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.p=Path(self.t.name)
        self.clock=lambda:self.now
        self.now=time.time()
        self.issuer=FakeIssuer(self.key)
        self.provider=Outlook(self.issuer.app,transport=self.issuer,clock=self.clock)
        self.secret=os.urandom(32)
        self.v=Vault(self.p,self.secret,"a",self.issuer.address,self.provider,clock=self.clock,allow_send=True)
        self.verdict="allow"
        self.s=SecurityService(self.p/"policy.db",clock=self.clock,tools=True,
                deliveries={GRAPH:self.v},detector=lambda *_:self.verdict)
        for a,d in (("a","desk"),("a","web"),("b","desk")):
            self.s.register_device(a,d)
        self.f=report(self.s)

    def begin(self):
        data=self.s.controls("a","desk",{"action":"link_outlook","operation_id":uuid4().hex})
        q=parse_qs(urlsplit(data["url"]).query)
        self.assertEqual(q["scope"],[SCOPE])
        self.assertEqual(q["code_challenge_method"],["S256"])
        self.assertNotIn("code_verifier",q)
        self.issuer.nonce=q["nonce"][0]
        self.issuer.challenge=q["code_challenge"][0]
        return q["state"][0]

    def link(self):
        self.v.callback(self.begin(),"test")
        self.assertTrue(self.s.device_state("a","desk")["outlook"]["linked"])
        return self.v.public("a")["ref"]

    def proposal(self, **kw):
        return self.s.propose("a","desk",dict(dict(connector=GRAPH,report_id=self.f["id"],
                              operation_id=uuid4().hex),**kw))

    def decide(self,p,d="approve",*,confirm=GRAPH):
        return self.s.decide("a","web",p["id"],dict(decision=d,intent_hash=p["intent_hash"],
                             operation_id=uuid4().hex,confirm_connector=confirm))

    def test_callback_requires_exact_host_state_pkce_and_once(self):
        state=self.begin()
        with callback_server(self.v,port=0) as server:
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                def send(value,host="localhost"):
                    c=HTTPConnection("127.0.0.1",server.server_port,timeout=4)
                    c.request("GET",CALLBACK_PATH+"?"+urlencode(dict(code="test",state=value)),
                              headers={"Host":host+":"+str(server.server_port)})
                    r=c.getresponse()
                    r.read()
                    c.close()
                    self.assertEqual(r.getheader("Cache-Control"),"no-store")
                    return r.status
                self.assertEqual(send(state,"wrong.invalid"),400)
                self.assertEqual(send("wrong"),400)
                self.assertEqual(send(state),303)
                self.assertEqual(send(state),400)
            finally:
                server.shutdown()
                thread.join(3)

    def test_wrong_mail_nonce_signature_audience_scope_and_expired(self):
        old=(self.issuer.address,self.issuer.scope,self.issuer.aud)
        for prop,bad in [("address","different@outlook.com"),("nonce","wrong"),("aud",str(uuid4())),
                         ("scope","Mail.Send Mail.Read"),("scope","")]:
            self.issuer.address,self.issuer.scope,self.issuer.aud=old
            state=self.begin()
            setattr(self.issuer,prop,bad)
            with self.assertRaises(SecurityError):
                self.v.callback(state,"test")
        with self.assertRaises(SecurityError):
            self.provider.verify("x.y.z")
        state=self.begin()
        self.now+=481
        with self.assertRaises(SecurityError):
            self.v.callback(state,"test")
        self.assertFalse(self.v.public("a")["linked"])

    def test_refresh_rotation_revocation_and_old_product_backup(self):
        from security.grant_vault import Vault
        ref=self.link()
        self.v.renew("a",ref)
        key=os.urandom(32)
        self.v.rekey(key)
        previous=Vault(self.p,self.secret,"a",self.issuer.address,self.provider)
        with self.assertRaises(SecurityError):
            previous.renew("a",ref)
        self.v.renew("a",ref)
        self.assertEqual(self.issuer.renewals,2)
        blob=(self.p/"grant.db").read_bytes()
        self.assertNotIn(self.issuer.token_marker.encode(),blob)
        self.v.revoke("a")
        (self.p/"grant.db").write_bytes(blob)
        self.assertFalse(self.v.public("a")["linked"])
        with self.assertRaises(SecurityError):
            self.v.renew("a",ref)

    def test_no_approval_no_recipient_change_no_mock_upgrade(self):
        self.link()
        with self.assertRaises(SecurityError):
            self.proposal(recipient="somewhere@example.com")
        p=self.proposal()
        self.assertNotIn("credential_ref",p)
        with self.assertRaises(SecurityError):
            self.decide(p,confirm=None)
        with self.assertRaises(SecurityError):
            self.s.propose("a","web",dict(replace_id=p["id"],subject="变更",purpose="测试",
                          recipient="a@example.com",body="test"))
        self.decide(p,"reject")
        self.s.run_once()
        self.assertEqual(self.issuer.sends,[])
        self.assertNotIn(self.issuer.token_marker,(self.p/"policy.db").read_bytes().decode(errors="replace"))
        self.assertNotIn(self.issuer.token_marker,str(self.s.activity("a",device="desk")))
        for key in ("access","refresh","_get","execute","rekey","grant"):
            with self.assertRaises(SecurityError):
                dispatch(self.v,{"operation":key,"account":"a"},enrollment=True)
        with self.assertRaises(SecurityError):
            self.v.public("b")

    def test_twenty_concurrent_reviews_only_one_accepted_and_not_completed(self):
        self.link()
        p=self.proposal()
        self.now+=1710
        def work(_):
            self.decide(p)
            self.s.run_once()
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(work,range(20)))
        self.assertEqual(len(self.issuer.sends),1)
        self.assertEqual(self.issuer.renewals,1)
        self.assertEqual(self.s.approval("a",p["id"])["status"],"accepted")
        msg=self.issuer.sends[0]["message"]
        self.assertEqual(msg["toRecipients"],[{"emailAddress":{"address":self.issuer.address}}])
        self.assertEqual(msg["body"]["content"],p["body"])
        self.assertEqual(base64.b64decode(msg["attachments"][0]["contentBytes"]),"本周完成 18 项".encode())
        self.assertFalse(self.v.public("a")["can_send"])
        with self.assertRaises(SecurityError):
            self.proposal()

    def test_one_trial_limit_survives_local_revoke_reconsent_and_restart(self):
        from security.grant_vault import Vault
        ref=self.link()
        p=self.proposal()
        self.decide(p)
        self.s.run_once()
        self.assertEqual(len(self.issuer.sends),1)
        self.v.revoke("a")
        self.assertNotEqual(ref,self.link())
        self.assertTrue(self.v.public("a")["consumed"])
        self.assertFalse(self.v.public("a")["can_send"])
        reopened=Vault(self.p,self.secret,"a",self.issuer.address,self.provider,allow_send=True)
        self.assertFalse(reopened.public("a")["can_send"])
        with self.assertRaises(SecurityError):
            self.proposal()
        self.assertEqual(len(self.issuer.sends),1)

    def test_old_consumption_snapshot_does_not_rearm_trial(self):
        from security.grant_vault import Vault
        self.link()
        journal=self.p/"consumed.db"
        before=journal.read_bytes()
        p=self.proposal()
        self.decide(p)
        self.s.run_once()
        self.assertEqual(len(self.issuer.sends),1)
        self.assertTrue(self.v.public("a")["consumed"])
        journal.write_bytes(before)
        with self.assertRaises(SecurityError):
            self.v.public("a")
        with self.assertRaises(SecurityError):
            Vault(self.p,self.secret,"a",self.issuer.address,self.provider,allow_send=True)
        self.assertEqual(len(self.issuer.sends),1)

    def test_rollback_of_both_sqlite_files_cannot_reactivate_a_revoked_grant(self):
        from security.grant_vault import Vault
        ref=self.link()
        backup={name:(self.p/name).read_bytes() for name in ("grant.db","consumed.db")}
        self.v.revoke("a")
        for name,data in backup.items():
            (self.p/name).write_bytes(data)
        with self.assertRaises(SecurityError):
            self.v.renew("a",ref)
        with self.assertRaises(SecurityError):
            Vault(self.p,self.secret,"a",self.issuer.address,self.provider,allow_send=True)
        self.assertEqual(self.issuer.renewals,0)

    def test_interrupted_checkpoint_write_cancels_the_journal_update(self):
        import sqlite3
        self.link()
        db=sqlite3.connect(self.p/"checkpoint.db")
        try:
            db.execute("""CREATE TRIGGER unavailable BEFORE INSERT ON watermark
                          BEGIN SELECT RAISE(ABORT,'interrupted checkpoint'); END""")
            with self.assertRaises(SecurityError):
                self.v.revoke("a")
            self.assertTrue(self.v.public("a")["linked"])
            db.execute("DROP TRIGGER unavailable")
        finally:
            db.close()
        self.v.revoke("a")
        self.assertFalse(self.v.public("a")["linked"])
        self.assertFalse(self.issuer.sends)

    def test_checkpoint_failure_stops_dispatch_before_provider(self):
        import sqlite3
        self.link()
        p=self.proposal()
        self.decide(p)
        db=sqlite3.connect(self.p/"checkpoint.db")
        try:
            db.execute("""CREATE TRIGGER unavailable BEFORE INSERT ON watermark
                          BEGIN SELECT RAISE(ABORT,'interrupted checkpoint'); END""")
            self.s.run_once()
        finally:
            db.close()
        self.assertEqual(self.issuer.sends,[])
        self.assertFalse(self.v.public("a")["consumed"])
        self.assertNotIn(self.s.approval("a",p["id"])["status"],("accepted","completed"))

    def test_disconnect_after_side_effect_no_retry(self):
        self.link()
        p=self.proposal()
        self.decide(p)
        self.issuer.disconnect=True
        self.s.run_once()
        self.now+=700
        for _ in range(4):
            self.s.run_once()
        self.assertEqual(self.s.approval("a",p["id"])["status"],"unknown")
        self.link()
        self.assertFalse(self.v.public("a")["can_send"])
        self.assertEqual(len(self.issuer.sends),1)

    def test_changed_file_target_or_revocation_after_review(self):
        self.link()
        p=self.proposal()
        self.decide(p)
        self.link()
        self.s.run_once()
        self.assertEqual(self.s.approval("a",p["id"])["status"],"invalidated")
        p=self.proposal()
        self.decide(p)
        with self.s._ledger.connect(write=True) as db:
            db.execute("UPDATE tool_files SET data=? WHERE id=?",(b"changed",self.f["id"]))
        self.s.run_once()
        self.assertEqual(self.s.approval("a",p["id"])["status"],"invalidated")
        self.f=report(self.s)
        p=self.proposal()
        self.decide(p)
        self.s.controls("a","web",{"action":"unlink_outlook","operation_id":"unlink"})
        self.s.run_once()
        self.assertEqual(self.s.approval("a",p["id"])["status"],"invalidated")
        self.assertEqual(self.issuer.sends,[])

    def test_risk_expiry_and_default_disabled(self):
        self.link()
        self.v.allow_send=False
        with self.assertRaises(SecurityError):
            self.proposal()
        self.v.allow_send=True
        self.verdict="review"
        with self.assertRaises(SecurityError):
            self.proposal()
        self.verdict="allow"
        p=self.proposal()
        self.decide(p)
        self.now+=601
        self.s.run_once()
        self.assertEqual(self.issuer.sends,[])

    def test_transport_binds_credentials_to_graph_and_never_redirects(self):
        class Response:
            status=202
            def __init__(self): self.seen=[]
            def request(self,*a,**kw): self.seen.append((a,kw))
            def close(self): pass
            def getresponse(self): return self
            def getheader(self,h,d=None): return d
        res=Response()
        targets=[]
        def connect(h,p):
            targets.append((h,p))
            return res
        self.assertTrue(_request("send",b"{}","TEST",connect=connect))
        self.assertEqual(targets,[("graph.microsoft.com",443)])
        self.assertEqual(res.seen[0][0],("POST","/v1.0/me/sendMail"))
        with self.assertRaises(SecurityError):
            _request("token",b"{}","TEST",connect=connect)
        res.status=307
        self.assertFalse(_request("send",b"{}","TEST",connect=connect))
        self.assertEqual(len(targets),2)
