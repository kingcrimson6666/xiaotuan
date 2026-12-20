"""Contract tests for the private read-only renderer. No host browser involved."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from security.ipc import create_server


@unittest.skipUnless(sys.platform=="linux","pipe descriptors are Linux only")
class BrowserPipeTests(unittest.TestCase):
    def setUp(self):
        from security.browser_read import Page
        self.req={"kind":"read","html":"<body>test</body>","dynamic":False,"url":"https://example.com/"}
        self.page=Page((1,2),self.req)
        self.page.send=Mock(return_value=1)
        self.page.frame="f"
        self.page.session="s"

    def paused(self, *, session="s", frame="f", method="GET", url=None, resource="Document"):
        self.page.event({"method":"Fetch.requestPaused","sessionId":session,
                         "params":{"requestId":"r","frameId":frame,"resourceType":resource,
                          "request":{"url":url or self.req["url"],"method":method}}})

    def test_one_document_fulfilled_without_network(self):
        self.paused()
        method,data=self.page.send.call_args.args
        self.assertEqual(method,"Fetch.fulfillRequest")
        headers={v["name"]:v["value"] for v in data["responseHeaders"]}
        policy=headers["Content-Security-Policy"]
        self.assertIn("connect-src 'none'",policy)
        self.assertIn("form-action 'none'",policy)
        self.assertIn("frame-src 'none'",policy)
        self.paused()
        self.assertEqual(self.page.send.call_args.args[0],"Fetch.failRequest")

    def test_nonmatching_requests_block_before_any_document(self):
        for fields in ({"resource":"Image"},{"frame":"x"},{"url":"https://test.invalid/"},{"method":"POST"}):
            self.paused(**fields)
            self.assertEqual(self.page.send.call_args.args[0],"Fetch.failRequest")
        self.assertFalse(self.page.fulfilled)
        self.assertEqual(self.page.blocked,4)
        with self.assertRaises(ValueError):
            self.paused(session="other")

    def test_no_untrusted_commands_or_extra_page(self):
        from security.browser_read import read_request
        self.assertEqual(self.req,read_request(json.dumps(self.req)))
        for more in ({"kind":"submit"},{"url":"file:///tmp/doc"},{"url":"http://example.com/"},
                     {"expression":"not a feature"},{"url":"https://u@example.com/"}):
            with self.assertRaises(ValueError):
                read_request(json.dumps(dict(self.req,**more)))
        for event in ("Page.windowOpen","Page.fileChooserOpened","Page.javascriptDialogOpening",
                      "Browser.downloadWillBegin"):
            with self.assertRaises(ValueError):
                self.page.event({"method":event})
        with self.assertRaises(ValueError):
            self.page.event({"method":"Target.targetCreated",
                             "params":{"targetInfo":{"type":"page","targetId":"other"}}})

    def test_authority_restart_rebinds_stale_listener_only(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"tools"
            def serve():
                return create_server(path, os.getuid(), None, runtime_account="test")
            with serve():
                with self.assertRaises(OSError):
                    serve()
            with serve():
                self.assertTrue(path.is_socket())
            other=path.with_name("file")
            other.write_text("preserved")
            with self.assertRaises(PermissionError):
                create_server(other, os.getuid(), None, runtime_account="test")
            self.assertEqual(other.read_text(),"preserved")
