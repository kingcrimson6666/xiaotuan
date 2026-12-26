"""Real workspace approvals. These tests do not use the user's credentials or profile."""
import json
import os
from pathlib import Path
import tempfile
import time
import threading
import unittest

from security.native_files import Workspace
from security.native_requests import AgentRequests
from security.native_settings import Settings, group_enabled


class Decisions(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.workspace=Workspace(self.root)
        self.settings=Settings(self.root)
        self.clock=105
        self.queue=AgentRequests(self.workspace,self.settings.path,ttl=3,clock=lambda:self.clock)
        self.results=[]

    def status(self):
        return self.queue.control("GET","native/requests",None)[1]

    def ask(self,action,**params):
        req={"action":action,"session":"test-1","params":params}
        runner=threading.Thread(target=lambda:self.results.append(self.queue.propose(req)))
        runner.start()
        self.addCleanup(runner.join,5)
        now=time.monotonic()
        while time.monotonic()<now+1.5:
            pending=self.status()["pending"]
            if pending:
                return pending[0]
            if not runner.is_alive():
                break
            time.sleep(.01)
        self.fail("no pending proposal")

    def decide(self,task,verb="approve"):
        return self.queue.control("POST","native/requests/"+task["id"]+"/"+verb,
                                  {key:task[key] for key in ("digest","preview")})

    def test_confirm_exactly_once_and_no_content_in_journal(self):
        path=self.workspace.root/"note.txt"
        task=self.ask("create",path="/workspace/note.txt",content="only-once")
        self.assertFalse(path.exists())
        self.assertEqual(self.decide(dict(task,digest="0"*64))[0],409)
        self.assertEqual(self.decide(dict(task,preview="different"))[0],409)
        self.assertFalse(path.exists())
        self.assertEqual(self.decide(task)[1]["status"],"completed")
        self.assertEqual(path.read_text(),"only-once")
        self.assertEqual(self.decide(task)[0],409)
        self.assertNotIn("only-once",json.dumps(self.status()))
        self.assertNotIn("note.txt",str(self.status()))
        self.assertEqual(self.status()["pending"],[])

    def test_deadline_reject_cancel_and_disable(self):
        task=self.ask("mkdir",path="/workspace/missing")
        self.assertEqual(self.decide(task,"reject")[1]["status"],"rejected")
        self.assertEqual(self.decide(task)[0],409)
        task=self.ask("mkdir",path="/workspace/missing")
        self.clock+=4
        self.assertEqual(self.decide(task)[0],409)
        task=self.ask("mkdir",path="/workspace/missing")
        self.settings("PUT","tools/toolsets/file",{},{"enabled":False})
        self.assertEqual(self.decide(task)[1]["status"],"failed")
        self.assertFalse((self.workspace.root/"missing").exists())
        self.assertFalse(group_enabled("file",self.settings.path))
        self.assertFalse(group_enabled("git",self.settings.path))
        self.assertFalse(group_enabled("file",self.root/"not-there"))

    def test_no_side_effects_on_bad_inputs(self):
        for action,params in [
            ("terminal",{"command":"sk-"+"x"*35,"path":"/workspace"}),
            ("terminal",{"command":"echo x","path":"/etc"}),
            ("terminal",{"command":"echo x","path":"/workspace","force":True}),
            ("terminal",{"command":"echo \u202ehello","path":"/workspace"}),
            ("list",{"path":"/workspace/../other"}),("read",{"path":"/workspace-evil/file"}),
            ("mcp_call",{"server":"not_found","name":"a","arguments":{"pass":"x"}}),
            ("cron_create",{"prompt":"x","name":"b","schedule":"3d","script":"a"}),
            ("approve",{}),("other",{}),
        ]:
            result=self.queue.propose({"action":action,"session":"session","params":params})
            self.assertIn("error",result)
            self.assertNotIn("sk-",str(result))
        self.assertEqual(self.status()["pending"],[])

    @unittest.skipUnless(os.name=="posix","requires Linux containment")
    def test_confirmed_and_cancelled_execution(self):
        for operation,data in [("terminal",{"command":"printf 'accepted' > approved"}),
                               ("python",{"code":"open('approved','w').write('accepted')"})]:
            path=self.workspace.root/"approved"
            task=self.ask(operation,path="/workspace",**data)
            self.decide(task,"reject")
            self.assertFalse(path.exists())
            task=self.ask(operation,path="/workspace",**data)
            self.assertEqual(self.decide(task)[1]["status"],"completed")
            self.assertEqual(path.read_text(),"accepted")
            path.unlink()

    @unittest.skipUnless(os.name=="posix","requires Linux containment")
    def test_mcp_changed_between_request_and_approval(self):
        initial=dict(name="size",command="python3",args=["initial.py"])
        self.assertEqual(self.workspace("POST","mcp/servers",{},initial)[0],200)
        task=self.ask("mcp_tools",server="size")
        self.assertIn("initial.py",task["preview"])
        changed=dict(initial,args=["new.py"])
        self.assertEqual(self.workspace("PUT","mcp/servers",{},dict(servers={"size":changed}))[0],200)
        self.assertEqual(self.decide(task)[1]["status"],"failed")
        self.assertEqual(self.decide(task)[0],409)

    def test_runtime_cannot_approve_or_acquire_other_scopes(self):
        task=self.ask("history",query="last Tuesday")
        self.assertIn("error",self.queue.propose({"session":"test-1","action":"approve","params":task}))
        self.assertIn("error",self.queue.propose({"session":"test-1","action":"memory_list","params":{}}))
        self.assertEqual(self.decide(task)[1]["status"],"approved")
        for _ in range(50):
            if self.results:
                break
            time.sleep(.01)
        self.assertEqual(self.results,[{"approved":True,"scope":"history"}])
