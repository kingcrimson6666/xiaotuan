import base64
import tempfile
import unittest
from pathlib import Path

from engine import Engine
from hermes_backend import HermesBackend
from security.ipc import runtime_request
from security.native_relay import permitted_frame
from security.service import SecurityService
from store import Store


class Integration(unittest.TestCase):
    def setUp(self):
        f=tempfile.TemporaryDirectory()
        self.addCleanup(f.cleanup)
        p=Path(f.name)
        self.backend=HermesBackend({"accounts":{"a":{"hermes_home":str(p/"hermes"),"safe_tools":True}},
                "database":str(p/"workspace"),"security":{"enabled":True,"socket":str(p/"auth.sock")}})
        self.s=SecurityService(p/"authority",tools=True)
        self.s.register_device("a","desk")
        self.s.register_device("a","mobile")
        self.s.register_device("b","desk")
        self.store=Store(p/"workspace")
        self.main=self.store.open("a")["main_id"]
        self.engine=Engine(self.store, object(),router=lambda t,c:[{"action":"new","text":"x"},
                          {"action":"new","text":"y"}],inline_routing=True)

    def test_main_and_native_use_a_single_task_and_device_lease(self):
        child = None
        for n in range(2):
            fid=self.s.tools.upload("a","desk",{"id":"test","size":4,"offset":0,"data":base64.b64encode(b"data").decode(),"name":"one.md"})["id"]
            entry=self.main if not n else child
            rid="qa-"+str(n)
            key=self.s.tools.prepare("a","desk",rid,{"file_id":fid},entry,"x y")
            q=self.engine.submit("a",rid,entry,"x y",work_id=key)
            self.assertEqual(len(q["dispatches"]),1)
            child=q["dispatches"][0]["target_id"]
            self.assertNotEqual(child,self.main)
            if n:
                self.assertEqual(child,entry)
            row=self.engine.claim()
            self.assertEqual(self.backend._work_key("a",child,row["id"]),key)
            self.s.tools.start("a",key,"s",row["id"],child)
            read={"session":"s","name":"pa_read_file","args":{"offset":0}}
            scope={"session":"s","name":"_turn_scope","args":{}}
            self.assertEqual(runtime_request(self.s,"a",scope)["value"],{"tools":["pa_read_file","pa_create_report"]})
            self.assertEqual(runtime_request(self.s,"b",scope)["status"],403)
            self.assertEqual(runtime_request(self.s,"a",dict(scope,args={"session":"other"}))["status"],403)
            self.assertEqual(runtime_request(self.s,"a",read)["value"]["text"],"data")
            self.assertEqual(runtime_request(self.s,"b",read)["status"],403)
            self.assertEqual(runtime_request(self.s,"a",dict(read,method="decide"))["status"],403)
            self.assertEqual(runtime_request(self.s,"a",dict(read,name="decide"))["status"],403)
            self.s.tools.invoke("a","s","pa_create_report",{"name":"out.md","text":"done"})
            self.s.tools.finish("a",key,row["id"])
            self.assertEqual(runtime_request(self.s,"a",scope)["status"],403)
            self.engine.finish(row,"completed",answer="收到")
            self.assertIn(rid,self.s.tools.summaries("a","mobile",[rid]))
            self.assertFalse(self.s.tools.summaries("b","desk",[rid]))
            with self.store.tx() as db:
                self.assertEqual(db.execute("SELECT evidence FROM records WHERE role='assistant' AND request_id=?",(rid,)).fetchone()[0],0)

    def test_native_create_never_trusts_client_toolsets(self):
        args={"jsonrpc":"2.0","id":1,"method":"session.create","params":{"toolsets":["terminal"]}}
        self.assertEqual(permitted_frame(args,safe_tools=True)["params"]["toolsets"],["pa_safe"])
        self.assertEqual(permitted_frame(args)["params"]["toolsets"],[])
