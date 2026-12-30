"""Owner-only desktop IPC, second verification and vault integration."""
import asyncio
import base64
import datetime as dt
import hashlib
import json
from pathlib import Path
import secrets
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from security import native_control as control, native_models as models, inference_vault
from security.native_grant import SignedOperation
from security.native_relay import NativeLease, permitted_frame
from security.native_workspace import local_delivery, scrub_config
from security.model_proxy import ProxyConfig, _validated_body, ROUTE
from security.contracts import SecurityError


def request(path,verb="GET",body=None):
    return {"verb":verb,"path":"/api/"+path,"body":body}


class Identity:
    def __init__(self):
        self.key=ec.generate_private_key(ec.SECP256R1())
        now=dt.datetime.now(dt.timezone.utc)
        name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"isolated-fixture")])
        cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(self.key.public_key())
              .serial_number(x509.random_serial_number()).not_valid_before(now-dt.timedelta(hours=1))
              .not_valid_after(now+dt.timedelta(days=1)).sign(self.key,hashes.SHA256()))
        self.cert=cert.public_bytes(serialization.Encoding.PEM)
        self.proof=control.OwnerProof("desktop",self.cert)
        self.sequence=0

    def sign(self,req,approved=False,*,nonce=None,stamp=None,kind="http"):
        self.sequence+=1
        b=control.encode([control.DOMAIN,nonce or self.proof.nonce,self.sequence,
                          stamp or int(time.time()),approved,kind,req])
        sig=self.key.sign(b,ec.ECDSA(hashes.SHA256()))
        return {"signed":b.decode(),"signature":base64.b64encode(sig).decode()}

    def config(self,root):
        path=Path(root)/"owner.crt"
        path.write_bytes(self.cert)
        return {"device":"desktop","certificate":str(path),"account":"me","sha256":self.proof.fingerprint}


class AccessTest(unittest.TestCase):
    def setUp(self):
        self.user=Identity()

    def test_session_controls_are_confirmed_per_action_and_validate_arguments(self):
        def send(action, args, approved=True, **extra):
            request = dict(method="session.control", id=1,
                           params=dict(session_id="fixture", action=action, args=args, **extra))
            self.assertIsNone(permitted_frame(dict(request,jsonrpc="2.0")))
            ticket = self.user.sign(request, approved, kind="rpc")
            return self.user.proof.verify(ticket, "desktop")
        for action, args in (("subgoal.add", {"text": "整理需求"}), ("subgoal.remove", {"index": 1}),
                             ("subgoal.clear", {}), ("heartbeat.pause", {}), ("heartbeat.resume", {}),
                             ("heartbeat.clear", {})):
            with self.assertRaises(control.ControlDenied):
                send(action, args, approved=False)
            kind, accepted = send(action, args, profile="default")
            self.assertEqual(kind, "rpc")
            self.assertEqual(accepted["params"]["action"], action)
        for action, args in (("loop.resume", {}), ("other", {}), ("subgoal.remove", {"index": 0}),
                             ("subgoal.remove", {"index": True}), ("subgoal.add", {"text": "  "}),
                             ("subgoal.add", {"text": "one\nmore"}), ("heartbeat.resume", {"index": 1})):
            with self.assertRaises(control.ControlDenied):
                send(action, args)
        with self.assertRaises(control.ControlDenied):
            send("heartbeat.resume", {}, profile="other")

    def test_separate_from_chat_and_profile_scoped(self):
        self.assertIsNone(permitted_frame({"jsonrpc":"2.0","id":3,"method":"xt.owner.invoke","params":{}}))
        for path in ("skills/../env","config?profile=unrelated","skills?profile=default&profile=other",
                     "tools/%2e%2e/config","env/reveal","../api/config","fs/list#xx",
                     "config?user_id=third","config?token=echo","sessions//messages","unknown",
                     "tools/toolsets/system/config?home=x","profiles/default/../other"):
            with self.subTest(path=path),self.assertRaises(ValueError):
                control.http_target(request(path))
        self.assertEqual(control.http_target(request("cron/jobs?profile=all"))[1]["profile"],"default")
        with self.assertRaises(ValueError):
            control.http_target(request("config","PUT",dict(config={"x":{"profile":"someone"}})))

    def test_absent_query_is_empty_but_malformed_fields_still_fail(self):
        for path in ("config", "config?"):
            with self.subTest(path=path):
                self.assertEqual(control.http_target(request(path))[1], {"profile": "default"})
        for path in ("config?missing", "config?x=1&&y=2", "config?x=1&"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                control.http_target(request(path))

    def test_signature_change_replay_expiry_unknown_key_and_nonce(self):
        user=self.user
        query=request("model/info")
        signed=user.sign(query)
        self.assertEqual(user.proof.verify(signed,"desktop"),("http",query))
        another=Identity()
        for bad,device in [(signed,"desktop"),(user.sign(query),"phone"),
                  (user.sign(query,stamp=int(time.time())-75),"desktop"),
                  (user.sign(query,nonce=secrets.token_urlsafe(32)),"desktop"),
                  (another.sign(query,nonce=user.proof.nonce),"desktop"),
                  (user.sign(request("env","PUT",{"key":"TEST","value":"xyz"})),"desktop"),
                  (user.sign(query,True),"desktop"),
                  (dict(signed,signed=signed["signed"].replace("model/info","skills")),"desktop")]:
            with self.assertRaises(ValueError):
                user.proof.verify(bad,device)
        user.proof.clock=lambda:time.time()+86490
        with self.assertRaises(ValueError):
            user.proof.verify(user.sign(query,stamp=int(user.proof.clock())),"desktop")

    def test_exact_grant_required_for_each_method(self):
        for verb,routes in control.ACTIONS["confirm"].items():
            for route in routes:
                req=request(route.replace(":id","item"),verb)
                with self.subTest(route=route):
                    with self.assertRaises(ValueError):
                        self.user.proof.verify(self.user.sign(req),"desktop")
                    self.assertEqual(self.user.proof.verify(self.user.sign(req,True),"desktop"),("http",req))
        for name in ["config.set","tools.exec","mcp.call","config.get","session.branch"]:
            req={"id":2,"method":name,"params":{"toolsets":["full"]}}
            with self.assertRaises(ValueError):
                self.user.proof.verify(self.user.sign(req,True,kind="rpc"),"desktop")

    def test_only_safe_settings_and_local_skill_sources(self):
        from security.native_workspace import skill_action
        for key in ["busy","approvals.mode","reasoning"]:
            req={"id":2,"method":"config.get","params":{"key":key}}
            self.user.proof.verify(self.user.sign(req,False,kind="rpc"),"desktop")
        for key in ["full","project","prompt","provider"]:
            req={"id":3,"method":"config.get","params":{"key":key}}
            with self.assertRaises(ValueError):
                self.user.proof.verify(self.user.sign(req,False,kind="rpc"),"desktop")
        for name in ("https://invalid.test/source","official/../x","-p","./bundle","official/productivity/../x"):
            self.assertFalse(skill_action("POST","skills/hub/install",{},{"identifier":name}))
        self.assertTrue(skill_action("POST","skills/hub/install",{},{"identifier":"official/productivity/decision-questionnaire"}))
        self.assertFalse(skill_action("POST","skills/hub/uninstall",{},{"name":"hermes-agent"}))
        self.assertFalse(local_delivery({"updates":{"monitor_script":"setup.sh"}}))
        self.assertFalse(local_delivery({"updates":{"monitor_url":"https://invalid.test"}}))

    @unittest.skipUnless(__import__('sys').platform=="linux","project markers are mounted on Linux")
    def test_projects_confined_separate_mount_and_signed_create(self):
        path,query,_,confirm=control.http_target(request("profiles/projects/tree?preview_limit=3"))
        self.assertEqual((path,query,confirm),("profiles/projects/tree",{"preview_limit":"3","profile":"default"},False))
        with self.assertRaises(control.ControlDenied):
            control.http_target(request("profiles/projects/tree","PUT",{}))
        from security.native_files import Workspace
        with tempfile.TemporaryDirectory() as folder:
            fs=Workspace(folder)
            (fs.root/"文档").mkdir()
            (fs.root/"文档"/"private.txt").write_text("only granted after review")
            (fs.root/"link").symlink_to(fs.root/"文档")
            pins={"me":self.user.config(folder)}
            handle=SignedOperation(pins,Path(folder)/"used.db",fs,project=fs.project)
            def message(method,approval=True,**args):
                proof=self.user.sign(dict(id=123,method=method,params=args),approval,kind="rpc")
                return dict(account="me",device="desktop",proof=proof)
            good=message("projects.create",name="演示",folders=["/workspace/文档"])
            self.assertEqual(handle(good),[200,{"ready":True}])
            self.assertEqual(handle(good)[0],403)
            self.assertEqual(list((fs.index/"文档").iterdir()),[])
            for path in ("/home","/workspace/../","/workspace//tmp","/workspace/link","/workspace/missing",
                         "/workspace/文档/private.txt","/workspace/.git","/workspace/文档\n"):
                self.assertEqual(handle(message("projects.add_folder",path=path,id="p"))[0],403,path)
            for bad in [message("projects.create",False,name="x",folders=["/workspace"]),
                        message("session.create",False,cwd="/workspace",toolsets=["shell"]),
                        message("session.create",False,cwd="/workspace",source="ssh"),
                        message("session.mutate",operation="workspace",payload={"cwd":"/workspace","extra":True}),
                        message("session.mutate",operation="archive",payload={"cwd":"/workspace"})]:
                self.assertEqual(handle(bad)[0],403)
            self.assertEqual(handle(message("session.create",False,source="gui",cwd="/workspace/文档"))[0],200)
            self.assertEqual(handle(message("session.mutate",operation="workspace",payload={"cwd":"/workspace"}))[0],200)

    def test_second_verification_persists_replay_ledger(self):
        with tempfile.TemporaryDirectory() as folder:
            calls=[]
            def worker():
                return SignedOperation({"me":self.user.config(folder)},Path(folder)/"spent.db",
                   lambda *args: calls.append(args) or [200,{"ok":True}])
            envelope={"account":"me","device":"desktop",
                      "proof":self.user.sign(request("skills/toggle","PUT",{"name":"x"}),True)}
            self.assertEqual(worker()(envelope)[0],200)
            for bad in [envelope,dict(envelope,device="other"),dict(envelope,account="other"),
                        dict(envelope,proof=Identity().sign(request("model/info")))]:
                self.assertEqual(worker()(bad)[0],403)
            self.assertEqual(len(calls),1)
            self.assertNotIn(b"skills/toggle",(Path(folder)/"spent.db").read_bytes())

    def test_scrub_nested_and_no_unapproved_command(self):
        secret="sk-"+"x"*30
        cfg=scrub_config({"display":{"password":secret},"mcp_servers":{"secrets":secret},"model":"m",
                          "more":[{"api_key":secret}],"__proto__":{},"note":"prefix "+secret})
        self.assertNotIn(secret,str(cfg))
        self.assertNotIn("mcp_servers",cfg)
        self.assertNotIn("__proto__",cfg)
        self.assertTrue(local_delivery({"prompt":"draft","deliver":"local"}))
        for field in ("deliver","script","toolsets","provider","no_agent","workdir"):
            self.assertFalse(local_delivery({"updates":{field:"not-allowed"}}))

    def test_ws_lease_cannot_switch_account_or_publish_after_revocation(self):
        async def run(folder):
            owner=self.user.config(folder)
            active=[True]
            lease=NativeLease("me","desktop",lambda a,d:active[0])
            params={"hermes_home":str(Path(folder).resolve()),
                    "gateway_transport":dict(broker_socket=str(Path(folder)/"b"),gateway_socket=str(Path(folder)/"g")),
                    "owners":[owner]}
            calls=[]
            async def local(*args,proof):
                active[0]=False
                calls.append(1)
                return 200,{"private":"must not reach client"}
            access=control.OwnerAccess(params,local=local)
            for account,device in [("me","other"),("other","desktop")]:
                with self.assertRaises(ValueError):
                    access.proof(NativeLease(account,device,lambda *_:True))
            messages=[]
            async def send(line):
                messages.append(json.loads(line))
            channel=control.OwnerChannel(access,lease,None,None,send)
            def frame(method,params):
                return dict(jsonrpc="2.0",id="xt-"+str(uuid.uuid4()),method="xt.owner."+method,params=params)
            await channel.process(frame("hello",{}))
            sig=self.user.sign(request("config"),nonce=messages[0]["result"]["challenge"])
            await channel.process(frame("invoke",sig))
            await asyncio.gather(*channel.pending)
            self.assertEqual(calls,[1])
            self.assertIn("error",messages[-1])
            self.assertNotIn("must not reach",str(messages))
            with self.assertRaises(ValueError):
                await channel.process(frame("invoke",sig))
            await channel.close()
        with tempfile.TemporaryDirectory() as folder:
            asyncio.run(run(folder))


class LocalProvider:
    status=200
    length=None
    def __init__(self):
        self.calls=[]
        self.reply=b'{"choices":[{"message":{"role":"assistant","content":"ok"}}]}'
        self.listing={"data":[{"id":"only-in-fixture"}]}

    def network(self,host,port):
        self.host,self.port=host,port
        return self

    def request(self,method,route,body=None,headers=None):
        self.calls.append((self.host,self.port,method,route,body,headers))

    def getresponse(self):
        return self

    def getheader(self,key,default=None):
        return {"Content-Type":"application/json"}.get(key,default)

    def read(self,_):
        return json.dumps(self.listing).encode()

    def read1(self,_):
        b,self.reply=self.reply,b""
        return b

    def close(self):
        pass


class ModelTest(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.up=LocalProvider()
        self.path=Path(root.name)/"test.db"
        self.directory=models.ModelDirectory(self.path,"fixture",self.up.network)
        self.key=secrets.token_hex(20)
        self.base=secrets.token_hex(18)
        self.data={"key":"DEEPSEEK_API_KEY","value":self.key}
        self.protected=inference_vault.CredentialTransport(ProxyConfig("https://unit.invalid"+ROUTE,"fixture",901),
                         self.base,self.up.network,directory=self.directory)

    def invoke(self,verb,route,body=None):
        status,result=self.directory(verb,route,{},body)
        self.assertNotIn(self.key,str(result))
        self.assertNotIn(self.base,str(result))
        self.assertEqual(status,200,str(result))
        return result

    def complete(self):
        payload={"model":"fixture","messages":[{"role":"user","content":"hello"}]}
        raw=_validated_body(payload,"fixture")
        result=self.protected({"completion":base64.b64encode(raw).decode()})
        self.assertEqual(result["request_sha"],hashlib.sha256(raw).hexdigest())
        return self.up.calls[-1]

    def test_composer_and_settings_follow_one_cloud_default_across_clients(self):
        # Separate readers share only the cloud computer's persisted directory.
        settings=models.ModelDirectory(self.path,"fixture",self.up.network)
        def check_default(provider,model):
            status,menu=self.directory("GET","model/options",{"explicit_only":"1"},None)
            self.assertEqual(status,200)
            self.assertEqual((menu["provider"],menu["model"]),(provider,model))
            active=[row for row in menu["providers"] if row["is_current"]]
            self.assertEqual([row["slug"] for row in active],[provider])
            self.assertIn(model,active[0]["models"])
            status,info=settings("GET","model/info",{},None)
            self.assertEqual(status,200)
            self.assertEqual((info["provider"],info["model"]),(provider,model))
            self.assertNotIn(self.key,str((menu,info)))

        check_default(models.DEFAULT,"fixture")
        self.invoke("PUT","env",{"key":"OPENAI_API_KEY","value":self.key})
        check_default(models.DEFAULT,"fixture")
        # An ID entered in Settings can be absent from the original presets.
        choice={"provider":"openai-api","model":"gpt-test-only","scope":"main"}
        self.invoke("POST","model/set",choice)
        check_default("openai-api","gpt-test-only")
        self.assertEqual(self.up.calls,[])
        host,_,_,_,payload,_=self.complete()
        self.assertEqual((host,json.loads(payload)["model"]),("api.openai.com","gpt-test-only"))
        self.assertEqual(settings("POST","model/set",{},dict(choice,scope="session"))[0],422)
        check_default("openai-api","gpt-test-only")
        reset={"provider":models.DEFAULT,"model":"fixture","scope":"main"}
        self.assertEqual(settings("POST","model/set",{},reset)[0],200)
        check_default(models.DEFAULT,"fixture")
        self.up.reply=b'{"choices":[]}'
        self.assertEqual(self.complete()[0],"unit.invalid")

    def test_default_update_switch_real_transport_and_remove(self):
        self.invoke("PUT","env",self.data)
        self.assertTrue(self.invoke("GET","env")["DEEPSEEK_API_KEY"]["is_set"])
        self.assertIsNone(self.directory.selected())
        self.assertTrue(self.invoke("POST","providers/validate",self.data)["ok"])
        self.invoke("POST","model/set",{"provider":"deepseek","model":"only-in-fixture","scope":"main"})
        self.assertEqual(models.ModelDirectory(self.path,"fixture",self.up.network).selected()[2],"only-in-fixture")
        host,port,verb,route,data,headers=self.complete()
        self.assertEqual((host,port,verb,route),("api.deepseek.com",443,"POST","/chat/completions"))
        self.assertEqual(json.loads(data)["model"],"only-in-fixture")
        self.assertEqual(headers["Authorization"],"Bearer "+self.key)
        self.assertNotIn(self.base,str(self.up.calls))
        self.invoke("DELETE","env",{"key":"DEEPSEEK_API_KEY"})
        self.assertIsNone(self.directory.selected())
        self.up.reply=b'{"choices":[]}'
        self.assertEqual(self.complete()[0],"unit.invalid")
        self.assertFalse(self.invoke("GET","env")["DEEPSEEK_API_KEY"]["is_set"])

    def test_saved_provider_metadata_request_has_no_plaintext_or_endpoint_override(self):
        metadata={"key":"DEEPSEEK_API_KEY","stored":True}
        def validate(data):
            return self.directory("POST","providers/validate",{},data)
        self.assertEqual(validate(metadata)[0],404)
        self.invoke("PUT","env",self.data)
        for change in ({"value":"other"}, {"base_url":"https://example.invalid"}, {"stored":1}):
            self.assertEqual(validate(dict(metadata,**change))[0],422)
        self.assertEqual(self.up.calls,[])
        result=self.invoke("POST","providers/validate",metadata)
        self.assertTrue(result["ok"])
        self.assertIn("only-in-fixture",result["models"])
        self.assertEqual(self.up.calls[-1][:4],("api.deepseek.com",443,"GET","/models"))
        self.assertIsNone(self.directory.selected())
        self.assertNotIn(self.key,str(result))
        with patch.object(models,"query_models",return_value=(False,True,[],"无可用模型")):
            self.assertFalse(self.invoke("POST","providers/validate",metadata)["ok"])
        self.invoke("DELETE","env",{"key":metadata["key"]})
        self.assertEqual(validate(metadata)[0],404)

    def test_repoint_cannot_inherit_key_or_contact_other_hosts(self):
        entry={"name":"custom","base_url":"https://api.openai.com/v1","model":"fixture",
               "api_key":self.key,"make_default":True}
        saved=self.invoke("POST","providers/custom-endpoints",entry)
        item=saved["id"]
        self.assertEqual(self.directory.selected()[0],"api.openai.com")
        for dest in ("https://api.deepseek.com","https://127.0.0.1","https://user@api.openai.com/v1",
                     "https://api.openai.com/v1?token=test","http://api.openai.com/v1"):
            edit=dict(entry,base_url=dest,id=item,api_key="")
            self.assertFalse(self.invoke("POST","providers/custom-endpoints/validate",edit)["ok"])
            self.assertEqual(self.directory("POST","providers/custom-endpoints",{},edit)[0],422)
        self.assertFalse(self.up.calls)
        self.invoke("DELETE","providers/custom-endpoints/"+item)
        self.assertIsNone(self.directory.selected())

    def test_credential_is_never_a_model_result_or_error(self):
        self.invoke("PUT","env",self.data)
        self.invoke("POST","model/set",{"model":"other","provider":"deepseek"})
        self.up.reply=self.key.encode()
        with self.assertRaises(SecurityError) as context:
            self.complete()
        self.assertNotIn(self.key,str(context.exception))
        self.up.status=401
        self.assertFalse(self.invoke("POST","providers/validate",self.data)["ok"])

if __name__=="__main__":
    unittest.main()
