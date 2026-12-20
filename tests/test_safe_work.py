import base64
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from security.contracts import SecurityError
from security.service import SecurityService
from security.tool_jobs import Work


class WorkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 100
        self.s = SecurityService(Path(self.tmp.name)/"auth.sqlite", clock=lambda:self.now)
        for owner, device in (("a","one"),("a","two"),("b","two")):
            self.s.register_device(owner,device)
        self.w = Work(self.s._ledger, clock=lambda:self.now)
        self.upload = self.file("note.md", "本周完成 3 个任务".encode())
        self.fid = self.upload["id"]

    def file(self,name,data,owner="a",device="one",key="file_1",size=None,offset=0):
        return self.w.upload(owner,device,dict(id=key,name=name,
             data=base64.b64encode(data).decode(),offset=offset,size=len(data) if size is None else size))

    def activate(self):
        key = self.w.prepare("a","one","r1",{"file_id":self.fid}, "entry","总结文件")
        self.w.start("a",key,"sid","attempt","child")
        return key

    def call(self,name="pa_read_file",args=None,sid="sid",account="a"):
        return self.w.invoke(account,sid,name,{"offset":0} if args is None else args)

    def test_turn_context_uses_fixed_scope_only_and_drops_untrusted_data(self):
        from deploy import pa_safe_tools
        from unittest.mock import patch
        with patch.object(pa_safe_tools,"invoke") as call:
            self.assertIsNone(pa_safe_tools.turn_context())
            call.assert_not_called()
            for invalid in ({},None,{"tools":["pa_create_report","send"]},{"error":"expired"}):
                call.return_value=invalid
                self.assertIsNone(pa_safe_tools.turn_context(session_id="sid"))
            call.return_value={"tools":["pa_create_report","pa_read_file"],"extra":"sensitive"}
            info=pa_safe_tools.turn_context(session_id="sid",user_message="private")
            self.assertNotIn("sensitive",str(info))
            self.assertNotIn("private",str(info))
            self.assertIn("pa_read_file",info["context"])
            self.assertNotIn("pa_read_source",info["context"])
            call.assert_called_with(pa_safe_tools.DEFAULT_SOCKET,"sid","_turn_scope",{})

    def test_model_receives_only_report_confirmation_and_errors(self):
        import json
        from unittest.mock import patch
        from deploy import pa_safe_tools
        handlers = {}
        def capture(**kw):
            handlers[kw["name"]] = kw["handler"]
        pa_safe_tools.register_at(capture,"socket",("pa_create_report","pa_read_file"))
        report=handlers["pa_create_report"]
        with patch.object(pa_safe_tools,"invoke") as call:
            call.return_value={"id":"internal","name":"本周.md","size":10,"sha256":"digest"}
            self.assertEqual(json.loads(report({},session_id="sid")),{"saved":True,"name":"本周.md","size":10})
            call.return_value={"name":"incomplete"}
            self.assertIn("error",json.loads(report({})))
            call.return_value={"error":"未核验"}
            self.assertEqual(json.loads(report({})),call.return_value)
            call.return_value={"source":"untrusted_file","text":"内容"}
            self.assertEqual(json.loads(handlers["pa_read_file"]({})),call.return_value)

    def test_explicit_grant_and_file_bound_to_task(self):
        with self.assertRaises(SecurityError):
            self.call()
        self.activate()
        self.assertEqual(self.call()["text"], "本周完成 3 个任务")
        for sid,account in (("sid","b"),("other","a")):
            with self.assertRaises(SecurityError):
                self.call(sid=sid,account=account)
        for bad in ({"offset":True},{"path":"note.md","offset":0},{"offset":-1}):
            with self.assertRaises(SecurityError):
                self.call(args=bad)
        with self.assertRaises(SecurityError):
            self.call("shell", {})
        self.now += 901
        with self.assertRaises(SecurityError):
            self.call()

    def test_immutable_report_and_idempotent_retries(self):
        key = self.activate()
        body = {"name":"周报.md","text":"完成 3 项。"}
        with self.assertRaises(SecurityError):
            self.call("pa_create_report",body)
        self.call()
        a = self.call("pa_create_report",body)
        self.assertEqual(self.call("pa_create_report",body),a)
        with self.assertRaises(SecurityError):
            self.call("pa_create_report",dict(body,text="改写"))
        self.w.finish("a",key,"attempt")
        with self.assertRaises(SecurityError):
            self.call()
        self.assertEqual(len(self.w.outputs("a","two","child")["files"]),1)
        self.assertFalse(self.w.outputs("b","two","child")["files"])
        self.assertFalse(self.w.outputs("a","two","other")["files"])
        self.assertEqual(base64.b64decode(self.w.part("a","two",a["id"],0)["data"]).decode(),body["text"])
        with self.assertRaises(SecurityError):
            self.w.part("b","two",a["id"],0)
        with self.assertRaises(SecurityError):
            self.w.start("a",key,"sid","new","child")

    def test_revocation_and_pause(self):
        self.activate()
        self.s.controls("a","two",{"action":"pause","operation_id":"p1"})
        with self.assertRaises(SecurityError):
            self.call()
        self.s.controls("a","two",{"action":"resume","operation_id":"p2"})
        with self.assertRaises(SecurityError):
            self.call()
        self.s.controls("a","two",{"action":"revoke_device","operation_id":"p3","target_id":"one"})
        with self.assertRaises(SecurityError):
            self.w.part("a","one",self.fid,0)

    def test_chunk_order_limit_retry_and_binding(self):
        for name in ("../a.md", "a.exe", "x.txt/1.md", "a\r.md", "C:note.md", "a\u202e.txt", "CON.txt"):
            with self.assertRaises(SecurityError):
                self.file(name,b"data",key="new")
        for data in (b"a\x00",b"\xff"):
            with self.assertRaises(SecurityError):
                self.file("x.txt",data,key="new")
        with self.assertRaises(SecurityError):
            self.file("x.txt",b"a",key="large",size=1048577)
        head = b"a"*49152
        tail = "证据".encode()
        size=len(head+tail)
        self.assertFalse(self.file("x.csv",head,key="new",size=size)["ready"])
        self.assertEqual(self.file("x.csv",head,key="new",size=size)["offset"],len(head))
        with self.assertRaises(SecurityError):
            self.file("x.csv",tail,key="new",size=size,offset=5)
        with self.assertRaises(SecurityError):
            self.file("x.csv",tail,key="new",size=size,offset=len(head),device="two")
        done=self.file("x.csv",tail,key="new",size=size,offset=len(head))
        self.assertTrue(done["ready"])
        self.assertEqual(done["sha256"],sha256(head+tail).hexdigest())
        self.assertEqual(self.file("x.csv",tail,key="new",size=size,offset=len(head)),done)
        with self.assertRaises(SecurityError):
            self.w.prepare("b","two","r1",{"file_id":done["id"]},"entry","x")
        key = self.activate()
        self.assertEqual(self.w.prepare("a","one","r1",{"file_id":self.fid},"entry","总结文件"),key)
        with self.assertRaises(SecurityError):
            self.w.prepare("a","one","r1",{"file_id":self.fid},"entry","改写")
