import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from security.contracts import SecurityError
from security.service import SecurityService
from security.model_proxy import public_addresses
from security.sources import Source, SourceReader, source_digest


class Result:
    def __init__(self, data=b"<script>bad()</script><article>Evidence 72</article>",status=200,**headers):
        self.buf=io.BytesIO(data)
        self.status=status
        self.headers={"Content-Type":"text/html",**headers}
        self.sent=[]
    def request(self,*args,**kwargs):
        self.sent.append((args,kwargs))
    def close(self): pass
    def getresponse(self): return self
    def getheader(self,k,d=None): return self.headers.get(k,d)
    def read1(self,n): return self.buf.read(n)


class References(unittest.TestCase):
    def test_renderer_admission_precedes_render_and_stays_private(self):
        from security.source_server import admitted_renderer
        calls=[]
        def renderer(item,body):
            calls.append((item,body))
            return "ok", False
        def denied():
            raise TimeoutError
        self.assertIs(admitted_renderer(renderer,None),renderer)
        with self.assertRaises(TimeoutError):
            admitted_renderer(renderer,denied)("fixture",b"test")
        self.assertFalse(calls)
        self.assertEqual(admitted_renderer(renderer,lambda:calls.append("admitted"))(
            "fixture",b"test"),("ok",False))
        self.assertEqual(calls,["admitted",("fixture",b"test")])

    def setUp(self):
        self.source=Source("demo","示例","https://example.com/")
        self.answer=Result()
        self.reader=SourceReader({"demo":self.source}, connect=lambda *_:self.answer)
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s=SecurityService(Path(tmp.name)/"db",tools={"reference":self.reader})
        self.s.register_device("a","d")
        self.w=self.s.tools

    def test_fixed_get_no_prompt_or_other_source(self):
        ref=self.w.capabilities("a","d")["sources"][0]
        with self.assertRaises(SecurityError):
            self.w.prepare("a","d","req",{"source_id":"demo","source_digest":"old"},"main","PRIVATE_TEST_NOTE")
        key=self.w.prepare("a","d","req",{"source_id":"demo","source_digest":ref["digest"]},"main","PRIVATE_TEST_NOTE")
        self.w.start("a",key,"s","t","c")
        for wrong in ({"url":"https://example.com/private"},{"query":"private"}):
            with self.assertRaises(SecurityError):
                self.w.invoke("a","s","pa_read_source",wrong)
        self.assertEqual(self.answer.sent,[])
        report={"name":"note.md","text":"72"}
        with self.assertRaises(SecurityError):
            self.w.invoke("a","s","pa_create_report",report)
        value=self.w.invoke("a","s","pa_read_source",{})
        self.assertEqual(value["text"],"Evidence 72")
        self.assertEqual(value["url"],self.source.url)
        self.assertEqual(self.answer.sent[0][0],("GET","/"))
        self.assertNotIn("PRIVATE_TEST_NOTE",repr(self.answer.sent))
        self.w.invoke("a","s","pa_create_report",report)
        self.assertEqual(len(self.w.outputs("a","d","c")["files"]),1)
        summary=self.w.summaries("a","d",["req"])["req"]
        self.assertEqual(summary["citation"]["url"],self.source.url)
        self.assertEqual(summary["citation"]["sha256"],value["sha256"])
        self.assertEqual(summary["artifact"]["name"],"note.md")

    def test_reject_address_changes_and_invalid_payload(self):
        for invalid in ("http://example.com/","https://example.com/?q=abc","https://a@example.com/",
                        "https://example.com/../secret","https://localhost/","https://127.0.0.1/"):
            with self.assertRaises(ValueError):
                Source("demo","demo",invalid)
        with patch("socket.getaddrinfo",return_value=[
            (2,1,0,"",("1.1.1.1",443)),(2,1,0,"",("127.0.0.1",443))]):
            with self.assertRaises(ValueError):
                public_addresses("example.com",443)
        for answer in (Result(status=302),Result(**{"Content-Encoding":"gzip"}),Result(b"x"*524289),
                       Result(b"\xff"),Result(**{"Location":"https://example.com/"}),Result(**{"Content-Type":"image/jpeg"})):
            self.answer=answer
            with self.assertRaises(SecurityError):
                self.reader("demo",source_digest(self.source))
            self.assertEqual(len(answer.sent),1)

    def test_pin_changes_revoke(self):
        s=self.source
        self.reader.sources["demo"]=Source("demo","other","https://example.com/changed")
        with self.assertRaises(SecurityError):
            self.reader("demo",source_digest(s))
        self.assertFalse(self.answer.sent)

    def test_json(self):
        s=Source("api","status","https://example.com/status","json")
        body=b'{"service":"OK"}'
        a=Result(body,**{"Content-Type":"application/json"})
        r=SourceReader({"api":s},connect=lambda *_:a)
        self.assertEqual(r("api",source_digest(s))["sha256"],hashlib.sha256(body).hexdigest())
