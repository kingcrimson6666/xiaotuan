"""Exercise provider refusal, native terminal events and both delivery paths with synthetic data."""
import base64
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

from engine import Engine
from hermes_backend import TurnFailed, completed
from intelligence import route
from security import inference_vault, model_bridge, model_proxy, peer_rpc
from security.contracts import SecurityError
from security.model_failure import (ModelRejection, NOTICES, QUOTA, RATE, check_provider,
                                    check_relay, error_code, turn_notice)
from store import Error, Store


SECRET = "synthetic-hidden-fixture"
TEXT = "把两份报告的结论整理成一页"
CFG = model_proxy.ProxyConfig("https://example.invalid/v1/chat/completions", "fixture", 55)
REQUEST = {"model":"fixture", "messages":[{"role":"user","content":TEXT}]}


class Provider:
    def __init__(self, status, body, media="application/json"):
        self.status = status
        self.media = media
        self.calls = 0
        self.reply = io.BytesIO(body if isinstance(body,bytes) else json.dumps(body).encode())

    def connect(self, host, port):
        assert host == CFG.host and port == 443
        return self

    def getheader(self, key, default=None):
        return self.media if key == "Content-Type" else default

    def request(self, method, path, body, headers):
        assert method == "POST" and path == model_proxy.ROUTE
        self.calls += 1

    def getresponse(self):
        return self

    def read1(self, size):
        return self.reply.read(min(31, size))

    def read(self, size):
        return self.reply.read(size)

    def close(self):
        pass


def post(handler, body):
    left, right = socket.socketpair()
    with left, right:
        left.settimeout(4)
        client = http.client.HTTPConnection("local")
        client.sock = left
        client.request("POST", model_proxy.ROUTE, json.dumps(body).encode(), {"Content-Type":"application/json"})
        handler(right, ("local",0), None)
        response = client.getresponse()
        return response.status, response.read()


class ModelSignals(unittest.TestCase):
    def test_provider_signals_and_safe_output(self):
        for status, data, code in [
            (402, {"error":{"message":SECRET}}, QUOTA),
            (429, {"error":{"code":"insufficient_quota","message":SECRET}}, QUOTA),
            (429, {"error":{"type":"insufficient_quota","message":SECRET}}, QUOTA),
            (403, {"error":{"code":"insufficient_balance"}}, QUOTA),
            (400, {"error":{"type":"invalid_request_error","message":"Insufficient Balance"}}, QUOTA),
            (429, {"error":{"message":"You exceeded your current quota, please check your plan."}}, QUOTA),
            (400, {"error":{"message":"您的账户余额不足"}}, QUOTA),
            (429, {"error":{"message":"Too many requests per minute"}}, RATE),
            (402, {"error":{"code":"rate_limit_exceeded"}}, RATE),
            (429, b"not json", RATE),
            (429, {"error":{"code":"rate_limit_exceeded","message":"insufficient quota per minute"}}, RATE),
        ]:
            with self.subTest(status=status, data=data):
                upstream=Provider(status,data)
                service=inference_vault.CredentialTransport(CFG,SECRET,upstream.connect)
                packet=model_proxy._validated_body(REQUEST,CFG.model)
                value=service({"completion":base64.b64encode(packet).decode()})
                self.assertEqual(value,{"failure":code,"request_sha":hashlib.sha256(packet).hexdigest()})
                with patch.object(inference_vault,"call",return_value=value), self.assertRaises(ModelRejection) as e:
                    inference_vault.CompletionClient("unused")(packet)
                self.assertEqual(e.exception.code,code)
                self.assertNotIn(SECRET,str(e.exception))
                self.assertNotIn(SECRET.encode(),e.exception.body())
                self.assertEqual(upstream.calls,1)

    def test_ordinary_error_or_chat_cannot_forge_a_billing_alert(self):
        for data in ({"error":{"message":"invalid request: insufficient balance"}},
                     {"error":{"message":"insufficient memory"}},
                     {"error":{"code":"context_length_exceeded"}},
                     {"choices":[{"message":{"content":QUOTA}}]},
                     {"choices":[{"delta":{"content":"余额不足"}}],"error":{"code":QUOTA}},
                     {"error":{"code":[QUOTA],"message":{}}}):
            self.assertIsNone(error_code(data))
        for status in (401,404,500,502,503):
            upstream=Provider(status, {"error":{"code":QUOTA}})
            check_provider(upstream,stream=False)
            self.assertEqual(upstream.reply.tell(),0)
        huge=Provider(400,b"x"*50000)
        check_provider(huge,stream=False)
        self.assertLessEqual(huge.reply.tell(),16385)
        check_relay(Provider(402,b'{"error":{"code":"insufficient_quota","private":"more"}}'))

    def test_vault_failure_requires_exact_schema_and_request_hash(self):
        sha=hashlib.sha256(b"request").hexdigest()
        for result in ({"request_sha":"0"*64,"failure":QUOTA},{"request_sha":sha,"failure":[QUOTA]},
                       {"request_sha":sha,"failure":"secret"},{"request_sha":sha,"failure":QUOTA,"reply":"QQ=="}):
            with patch.object(inference_vault,"call",return_value=result),self.assertRaises(SecurityError):
                inference_vault.CompletionClient("unused")(b"request")

    def test_proxy_and_bridge_allow_only_canonical_errors(self):
        for code in (QUOTA, RATE):
            rejected = ModelRejection(code)
            upstream=Provider(rejected.status,{"error":{"code":code,"message":SECRET}})
            handler = model_proxy.make_handler(CFG,SECRET,peer_allowed=lambda _:True,connect=upstream.connect)
            status, body = post(handler,REQUEST)
            self.assertEqual((status,body),(rejected.status,rejected.body()))
            bridge = model_bridge.make_bridge_handler("unused",connect=lambda _:Provider(status,body))
            self.assertEqual(post(bridge,REQUEST),(status,body))
            bridge = model_bridge.make_bridge_handler("unused",connect=lambda _:Provider(status,SECRET.encode()))
            denied, raw=post(bridge,REQUEST)
            self.assertEqual(denied,502)
            self.assertNotIn(SECRET.encode(),raw)

    def test_error_during_stream_is_not_a_successful_answer(self):
        raw = b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\ndata: {"error":{"code":"insufficient_quota"}}\n\n'
        for stream, data in [(True,raw),(False,b'{"error":{"code":"insufficient_quota"}}')]:
            handler=model_proxy.make_handler(CFG,None,peer_allowed=lambda _:True,
                    detector=lambda *_:"allow",completion=lambda packet:data)
            self.assertEqual(post(handler,dict(REQUEST,stream=stream)),(402,ModelRejection(QUOTA).body()))
        upstream=Provider(200,{"error":{"code":QUOTA}})
        with self.assertRaises(ModelRejection):
            check_provider(upstream,stream=True)

    @unittest.skipUnless(hasattr(socket,"SO_PEERCRED"),"Linux protected sockets")
    def test_vault_rpc_to_bridge_and_router(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"vault"
            source=Provider(429,{"error":{"code":QUOTA,"message":SECRET}})
            service=inference_vault.CredentialTransport(CFG,SECRET,source.connect)
            with peer_rpc.serve(path,{os.getuid()},service,limit=inference_vault.WIRE_LIMIT) as svr:
                thread=threading.Thread(target=svr.handle_request,daemon=True)
                thread.start()
                handler=model_proxy.make_handler(CFG,None,peer_allowed=lambda _:True,detector=lambda *_:"allow",
                                                 completion=inference_vault.CompletionClient(path))
                status,data=post(handler,REQUEST)
                thread.join(3)
            self.assertEqual((status,data),(402,ModelRejection(QUOTA).body()))
            with patch.dict(os.environ,{"PA_ROUTER_MODEL":"fixture","PA_ROUTER_SOCKET":"/test-model"}), \
                 patch("security.model_bridge.ModelUnixConnection",return_value=Provider(status,data)), \
                 self.assertRaises(ModelRejection) as err:
                route(TEXT,[])
            self.assertEqual(err.exception.code,QUOTA)
            self.assertEqual(source.calls,1)

    def test_admission_status_and_native_signal_all_must_match(self):
        for layer, key, expected in [("billing","billing",QUOTA),("provider","rate_limit",RATE)]:
            event={"type":"message.complete","payload":{"admission_id":"a","status":"error",
                    "text":SECRET,"error_surface":{"layer":layer,"code":key}}}
            self.assertIsNone(completed([event],"b"))
            with self.assertRaises(TurnFailed) as err:
                completed([event],"a")
            self.assertEqual(str(err.exception),NOTICES[expected])
            event["payload"].update(status="complete",text="讲讲余额不足是什么意思")
            self.assertEqual(completed([event],"a"),"讲讲余额不足是什么意思")
        self.assertEqual(turn_notice({"status":"error","failure_reason":"billing"}),NOTICES[QUOTA])
        self.assertIsNone(turn_notice({"status":"failed","text":"insufficient_quota","error_surface":"billing"}))
        self.assertIsNone(turn_notice({"status":"error","error_surface":{"layer":"billing","code":"billing_unverified"}}))
        self.assertIsNone(turn_notice({"status":"cancelled","failure_reason":"billing","billing":{}}))


class Delivery(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/"inbox")
        self.account="fixture"
        self.main=self.store.open(self.account)["main_id"]
        self.worker_calls=0
        self.rejected=True
        self.router_failed=True
        from types import SimpleNamespace
        self.engine=Engine(self.store,SimpleNamespace(run=self.run_worker),router=self.route)

    def route(self,text,_):
        if self.router_failed:
            raise ModelRejection(QUOTA)
        return [{"action":"new","text":x,"title":x} for x in text.split("，")]

    def run_worker(self,*_):
        self.worker_calls+=1
        if self.rejected:
            return completed([{"type":"message.complete","payload":{"admission_id":"ok","status":"error",
                "error_surface":{"layer":"billing","code":"billing"},"text":SECRET}}],"ok")
        return "已完成"

    def dispatches(self):
        return self.store.request(self.account,"req")["dispatches"]

    def send(self,entry=None,text=TEXT):
        self.engine.submit(self.account,"req",entry or self.main,text)
        if not entry:
            self.assertTrue(self.engine.route_next())
        return self.dispatches()[0]

    def retry(self,d):
        return self.engine.retry(self.account,d["id"],d["version"],"retry-v"+str(d["version"]))

    def alerts(self,cid):
        return [row["dispatch"] for row in self.store.timeline(self.account,cid)["items"]
                if row.get("dispatch",{}).get("error")]

    def test_router_refusal_retries_once_and_preserves_the_original(self):
        d=self.send(text="整理文件，起草邀请")
        self.assertEqual((d["status"],d["target_id"],d["submission_id"],d["error_code"]),("failed",None,None,QUOTA))
        self.assertEqual(self.alerts(self.main),[d])
        self.assertIsNone(self.engine.claim())
        self.assertEqual(self.retry(d),self.retry(d))
        self.assertTrue(self.engine.route_next())
        self.assertFalse(self.engine.route_next())
        again=self.dispatches()[0]
        self.assertEqual(again["id"],d["id"])
        self.assertEqual(len(self.alerts(self.main)),1)
        self.assertEqual(self.worker_calls,0)
        self.router_failed=False
        self.rejected=False
        self.retry(again)
        self.assertTrue(self.engine.route_next())
        self.assertEqual(len(self.dispatches()),2)
        self.assertEqual(self.dispatches()[0]["id"],d["id"])
        for _ in range(2):
            self.engine.execute(self.engine.claim())
        self.assertEqual(self.worker_calls,2)
        self.assertEqual(self.alerts(self.main),[])
        self.assertEqual([r["status"] for r in self.dispatches()],["completed","completed"])
        self.assertEqual([r["role"] for r in self.store.timeline(self.account,self.main)["items"]],
                         ["user","dispatch","dispatch"])

    def test_worker_refusal_visible_in_main_and_child(self):
        self.router_failed=False
        d=self.send()
        self.engine.execute(self.engine.claim())
        failed=self.dispatches()[0]
        self.assertEqual(failed["status"],"failed")
        self.assertIsNone(failed["result_id"])
        for cid in (self.main,d["target_id"]):
            self.assertEqual(self.alerts(cid)[0]["error"],NOTICES[QUOTA])
            self.assertEqual(self.alerts(cid)[0]["error_code"],QUOTA)
        self.assertIsNone(self.engine.claim())
        self.assertEqual(self.worker_calls,1)
        self.assertFalse(any(r.get("unread") for r in self.store.open(self.account)["conversations"]))
        self.rejected=False
        self.retry(failed)
        self.retry(failed)
        self.engine.execute(self.engine.claim())
        self.assertIsNone(self.engine.claim())
        self.assertEqual(self.worker_calls,2)
        self.assertNotIn("error_code",self.dispatches()[0])
        self.assertEqual(self.alerts(self.main),[])
        self.assertEqual(self.alerts(d["target_id"]),[])

    def test_explicit_child_and_manual_redirect(self):
        child=self.store.create(self.account,"计划")["id"]
        d=self.send()
        self.engine.redirect(self.account,d["id"],child,d["version"])
        self.engine.execute(self.engine.claim())
        self.assertEqual(len(self.alerts(child)),1)
        self.assertFalse(self.engine.route_next())
        self.engine.submit(self.account,"second",child,"下一件事")
        self.engine.execute(self.engine.claim())
        self.assertEqual(len(self.alerts(child)),2)
        self.assertEqual(self.worker_calls,2)

    def test_no_parallel_redirect_or_cross_account_retry(self):
        child=self.store.create(self.account,"计划")["id"]
        d=self.send()
        with self.assertRaises(Error):
            self.engine.retry("another",d["id"],d["version"])
        self.retry(d)
        with self.assertRaises(Error):
            self.engine.redirect(self.account,d["id"],child,self.dispatches()[0]["version"])
        self.assertTrue(self.engine.route_next())
        self.assertIsNone(self.engine.claim())
