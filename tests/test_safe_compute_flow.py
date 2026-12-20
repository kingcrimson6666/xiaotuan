import base64
from pathlib import Path
import tempfile
import unittest

from security.contracts import SecurityError
from security.service import SecurityService


class ComputeFlow(unittest.TestCase):
    def test_csv_only_and_revocation_after_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls=[]
            def calculate(name,args,text):
                calls.append(name)
                service.controls("demo","two",{"action":"pause","operation_id":"pause1"})
                return {"result":2}
            service=SecurityService(Path(tmp)/"db",tools={"compute":calculate})
            service.register_device("demo","one")
            service.register_device("demo","two")
            data=b"a,b\n123,4\n"
            for ext in ("md","csv"):
                w=service.tools
                f=w.upload("demo","one",{"id":ext,"size":len(data),"offset":0,"name":"hello."+ext,
                                      "data":base64.b64encode(data).decode()})
                key=w.prepare("demo","one",ext,{"file_id":f["id"]},"main","calculate")
                tools=w.start("demo",key,ext,ext,"test")["tools"]
                self.assertEqual("pa_python" in tools,ext=="csv")
                w.invoke("demo",ext,"pa_read_file",{"offset":0})
                with self.assertRaises(SecurityError):
                    w.invoke("demo",ext,"pa_python",{"program":"result=2"})
                self.assertEqual(len(calls),int(ext=="csv"))
