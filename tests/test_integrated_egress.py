from hashlib import sha256
import os
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

from security.contracts import SecurityError
from security.egress import HELLO, connector, inference_listener, page_request
from security.model_proxy import public_addresses
from security.service import SecurityService
from security.sources import Source, SourceReader, resolve_source, source_digest

DOC = Source("docs","语言手册","https://docs.python.org/3/","browser","/3/")
TABLE = {DOC.id:DOC}
URL = "https://docs.python.org/3/library/csv.html"


class PageTests(unittest.TestCase):
    def test_exact_permission_and_no_side_channels(self):
        entry = resolve_source(TABLE, "docs", URL)
        calls = []
        request = {"source":"docs","digest":source_digest(entry),"url":entry.url}
        def fetch(e):
            calls.append(e)
            return b"registered"
        for change in ({"source":"other"}, {"url": URL+"?q=note"}, {"body":"private"},
                       {"method":"POST"}, {"digest":source_digest(DOC)}, {"headers":{}},
                       {"url":DOC.url}, {"url":"https://docs.python.org/2/"},
                       {"url":None}):
            with self.assertRaises(SecurityError):
                page_request(TABLE, {**request,**change}, fetch=fetch)
        self.assertFalse(calls)
        result = page_request(TABLE,request,fetch=fetch)
        self.assertEqual(result["sha"],sha256(b"registered").hexdigest())
        self.assertEqual(calls,[entry])

    def test_public_directory_is_an_exact_origin_and_path(self):
        for bad in ("https://python.org/3/example.html","https://docs.python.org.e.invalid/3/",
                    "https://docs.python.org:444/3/", "https://other@docs.python.org/3/",
                    "https://docs.python.org/3/./a.html","https://docs.python.org/3/%2e/a.html",
                    "http://docs.python.org/3/", "https://docs.python.org/3/#frag",DOC.url+"bin.zip",
                    DOC.url+"../next/",DOC.url+"/other/",DOC.url+"a"*500+".html"):
            with self.subTest(url=bad), self.assertRaises(SecurityError):
                resolve_source(TABLE,"docs",bad)
        with self.assertRaises(SecurityError):
            resolve_source({"x":Source("x","示例","https://example.com/")},"x","https://example.com/a.html")

    def test_origin_bound_for_user_task_and_browser(self):
        reads=[]
        worker=SourceReader(TABLE,channel=lambda s: reads.append(s.url) or b"source",
                           browser=lambda s,b: ("rendered "+s.id,False))
        with tempfile.TemporaryDirectory() as root:
            s=SecurityService(Path(root)/"work",tools={"reference":worker})
            s.register_device("a","desk")
            w=s.tools
            ref={"source_id":"docs","source_digest":source_digest(DOC),"source_url":URL}
            key=w.prepare("a","desk","task",ref,"main","读取所选网页")
            w.start("a",key,"sid","try","child")
            with self.assertRaises(SecurityError):
                w.invoke("a","sid","pa_read_source",{"url":DOC.url})
            self.assertEqual(w.invoke("a","sid","pa_read_source",{})["text"],"rendered docs")
            self.assertEqual(reads,[URL])
            self.assertEqual(w.summaries("a","desk",["task"])["task"]["citation"]["url"], URL)

    def test_private_mixed_results_and_unexpected_model_targets(self):
        for ip in ("127.0.0.1","10.1.2.3","169.254.169.254","::1","::ffff:192.168.1.1","fc00::7","100.64.0.1"):
            rr = [(0,0,0,None,("1.1.1.1",443)),(0,0,0,None,(ip,443))]
            with patch("socket.getaddrinfo",return_value=rr), self.assertRaises(ValueError):
                public_addresses("test.invalid",443)
        for params in [("other.invalid",443), ("test.invalid",80)]:
            with self.assertRaises(ValueError):
                connector(Path("unused"), "test.invalid")(*params)


@unittest.skipUnless(hasattr(socket,"SO_PEERCRED"),"Linux peer credentials")
class Broker(unittest.TestCase):
    def test_peer_check_and_fixed_protocol(self):
        for permitted in (True, False):
            with tempfile.TemporaryDirectory() as root:
                path=Path(root)/"model"
                hosts=[]
                remote, server = socket.socketpair()
                def dial(host):
                    hosts.append(host)
                    return server
                uid = os.getuid() if permitted else os.getuid()+1
                with remote,server,inference_listener(path,uid,"model.invalid",connect=dial) as service:
                    t=threading.Thread(target=service.serve_forever,daemon=True)
                    t.start()
                    try:
                        remote.settimeout(2)
                        with socket.socket(socket.AF_UNIX) as client:
                            client.settimeout(2)
                            client.connect(str(path))
                            if not permitted:
                                self.assertEqual(client.recv(1),b"")
                                self.assertFalse(hosts)
                                continue
                            client.sendall(HELLO)
                            self.assertEqual(client.recv(1),b"1")
                            self.assertEqual(hosts,["model.invalid"])
                            client.sendall(b"test")
                            self.assertEqual(remote.recv(4),b"test")
                            remote.sendall(b"ok")
                            self.assertEqual(client.recv(2),b"ok")
                    finally:
                        service.shutdown()
                        t.join(2)
