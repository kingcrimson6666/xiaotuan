import base64
from pathlib import Path
import tempfile
import unittest

from security.contracts import SecurityError
from security.service import SecurityService


class Workspace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 86400
        self.db = Path(self.tmp.name) / "work"
        self.s = SecurityService(self.db, tools=True, clock=lambda:self.now)
        for user, device in (("a","desk"),("a","web"),("b","desk")):
            self.s.register_device(user, device)
        self.w = self.s.tools
        self.source = self.upload(0)

    def upload(self, n):
        raw = ("task "+str(n)).encode()
        return self.w.upload("a","desk",dict(id="raw"+str(n),name="note.txt",offset=0,
                            size=len(raw),data=base64.b64encode(raw).decode()))

    def selection(self, f):
        return {"file_id":f["id"], "file_sha256": f["sha256"]}

    def pin(self, pinned, device="desk", sha=None):
        return self.s.workspace_tool("retain","a",device,dict(
            file_id=self.source["id"],sha256=sha or self.source["sha256"],pinned=pinned))

    def test_retention_expiry_and_device_boundary(self):
        for args in [(True, "web"),(True,"desk","wrong"),(1,"desk")]:
            with self.assertRaises(SecurityError):
                self.pin(*args)
        self.assertFalse(self.w.library("a","web")["files"])
        self.assertFalse(self.w.library("b","desk")["files"])
        self.pin(True)
        self.pin(True)
        self.now += 86405
        self.upload(1)
        reopened = SecurityService(self.db, tools=True, clock=lambda:self.now)
        r = reopened.tools.library("a","desk")["files"]
        self.assertTrue(r[0]["pinned"])
        self.assertIsNone(r[0]["expires"])
        self.assertNotIn("data",r[0])
        self.assertEqual(r[0]["id"],self.source["id"])
        grant = self.selection(r[0])
        for device, params in (("web",grant),("desk",{"file_id":grant["file_id"]}),
                               ("desk",{**grant,"file_sha256":"wrong"})):
            with self.assertRaises(SecurityError):
                self.w.prepare("a",device,"wrong",params,"main","核对")
        self.pin(False)
        self.assertEqual(len(self.w.library("a","desk")["files"]),1)
        with self.assertRaises(SecurityError):
            self.w.prepare("a","desk","old",grant,"main","核对")

    def test_output_reuse_is_a_fresh_version_bound_grant(self):
        work = self.w
        task = work.prepare("a","desk","q",self.selection(self.source),"main","核对")
        work.start("a",task,"sid","a","c")
        work.invoke("a","sid","pa_read_file",{"offset":0})
        report = work.invoke("a","sid","pa_create_report",{"name":"结果.md","text":"结果 42"})
        work.finish("a",task,"a")
        view = work.library("a","web")["files"]
        self.assertEqual([f["kind"] for f in view],["report"])
        ref = self.selection(view[0])
        for actor, params in (("b",ref),("a",{"file_id":report["id"]}),("a",{**ref,"file_sha256":"f"*64})):
            with self.assertRaises(SecurityError):
                work.prepare(actor,"desk","q2",params,"main","核对")
        second = work.prepare("a","web","q3",ref,"main","核对")
        work.start("a",second,"next","b","d")
        self.assertEqual(work.invoke("a","next","pa_read_file",{"offset":0})["text"],"结果 42")
        with self.assertRaises(SecurityError):
            work.invoke("a","sid","pa_read_file",{"offset":0})

    def test_pagination_and_pause(self):
        for i in range(1,24):
            self.upload(i)
        first = self.w.library("a","desk")
        self.assertEqual(first["next"],20)
        last = self.w.library("a","desk",first["next"])
        self.assertIsNone(last["next"])
        self.assertEqual(len({f["id"] for f in first["files"]+last["files"]}),24)
        self.s.controls("a","web",{"operation_id":"block","action":"pause"})
        with self.assertRaises(SecurityError):
            self.w.library("a","desk")
        with self.assertRaises(SecurityError):
            self.pin(True)
