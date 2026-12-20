import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path


class HttpContract(unittest.TestCase):
    def setUp(self):
        from server import make_server
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        class StoreFixture:
            def open(self, account):
                return {"main_id": account, "conversations": [], "cursor": 0}
        class EngineFixture:
            def native_bindings(self,account,ensure_children=False):
                return {"conversation-"+account:"stored-"+account}
        self.http = make_server(("127.0.0.1", 0), StoreFixture(), EngineFixture(),
                                {"alpha": "test-access","beta":"other-access"}, Path(self.tmp.name))
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def request(self, path, data, headers=None):
        conn = http.client.HTTPConnection(*self.http.server_address)
        conn.request("POST", path, json.dumps(data), {
            "Content-Type": "application/json", **(headers or {})})
        response = conn.getresponse()
        result = response.status, response.getheader("Set-Cookie"), response.read()
        conn.close()
        return result

    def test_authenticated_account_comes_from_cookie(self):
        self.assertEqual(self.request("/v1/workspace/open", {})[0], 401)
        status, cookie, _ = self.request("/v1/login", {"token": "test-access"})
        self.assertEqual(status, 200)
        headers = {"Cookie": cookie.split(";")[0]}
        status, _, data = self.request("/v1/workspace/open", {"account": "another"}, headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["main_id"], "alpha")
        self.assertEqual(self.request("/v1/logout", {}, headers)[0], 200)
        self.assertEqual(self.request("/v1/workspace/open", {}, headers)[0], 401)

    def test_disallow_foreign_origin(self):
        self.assertEqual(self.request("/v1/login", {"token": "test-access"},
                                      {"Origin": "https://foreign.example"})[0], 403)

    def test_native_binding_lookup_is_scoped_to_authenticated_cookie(self):
        def bindings(cookie=None):
            conn=http.client.HTTPConnection(*self.http.server_address)
            conn.request("GET","/v1/native/bindings?account=beta",headers={"Cookie":cookie} if cookie else {})
            response=conn.getresponse()
            result=response.status,json.loads(response.read())
            conn.close()
            return result
        self.assertEqual(bindings()[0],401)
        _,cookie,_=self.request("/v1/login",{"token":"test-access"})
        self.assertEqual(bindings(cookie.split(";")[0]),(200,{"bindings":{"conversation-alpha":"stored-alpha"}}))
