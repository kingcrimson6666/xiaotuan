import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

from security.native_files import Workspace
from security.native_settings import Settings, load_overlay


class WorkspaceCases(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.area=Workspace(self.root)
        self.settings=Settings(self.root)

    def write(self,name,data):
        return self.area("POST","fs/write-text",{},dict(path="/workspace/"+name,content=data))

    def test_contained_read_edit_conflict_rename_trash(self):
        self.assertEqual(self.area("GET","fs/default-cwd",{},None)[1]["cwd"],"/workspace")
        self.assertEqual(self.area("POST","files/mkdir",{},{"path":"/workspace/文档"})[0],200)
        self.assertEqual(self.write("文档/汇总.md","资料")[0],200)
        q={"path":"/workspace/文档/汇总.md"}
        snapshot=self.area("GET","fs/read-text",q,None)[1]
        self.assertEqual(snapshot["text"],"资料")
        self.assertEqual(self.write("文档/汇总.md","无版本覆盖")[0],409)
        self.assertEqual(self.area("POST","fs/write-text",{},dict(q,content="更新",stamp=snapshot["stamp"]))[0],200)
        self.assertEqual(self.area("POST","fs/write-text",{},dict(q,content="过期",stamp=snapshot["stamp"]))[0],409)
        self.assertEqual(self.area("GET","fs/read-text",q,None)[1]["text"],"更新")
        renamed=self.area("POST","fs/rename",{},dict(q,name="新名.md"))[1]
        self.assertEqual(renamed["path"],"/workspace/文档/新名.md")
        self.assertEqual(self.area("POST","fs/trash",{},renamed)[0],200)
        self.assertEqual(len(list(self.area.bin.iterdir())),1)
        self.assertEqual(self.area("GET","fs/list",{"path":"/workspace/文档"},None)[1]["entries"],[])

    def test_protected_data_cannot_be_destroyed_by_a_preview(self):
        secret="sk-"+"k"*23
        self.assertEqual(self.write("s.txt",secret)[0],200)
        item=self.area("GET","fs/read-text",{"path":"/workspace/s.txt"},None)[1]
        self.assertTrue(item["redacted"] and item["truncated"])
        self.assertNotIn(secret,str(item))
        self.assertEqual(self.write("s.txt","modified preview")[0],403)
        self.assertEqual((self.area.root/"s.txt").read_text(),secret)

    def test_signed_file_import_is_atomic_no_clobber_and_export_detects_change(self):
        import base64,hashlib
        data=bytes(range(256))*300
        q=dict(path="/workspace/图片.png")
        first=dict(q,action="import",offset=0,size=len(data),sha256=hashlib.sha256(data).hexdigest(),
                   id="a"*32,data=base64.b64encode(data[:65536]).decode())
        last=dict(first,offset=65536,data=base64.b64encode(data[65536:]).decode())
        def call(body):
            return self.area("POST","fs/transfer",{},body)
        self.assertEqual(call(last)[0],422)
        self.assertEqual(call(first)[1]["offset"],65536)
        self.assertEqual(self.area("GET","fs/list",{},None)[1]["entries"],[])
        self.assertEqual(call(dict(last,path="/workspace/other"))[0],422)
        self.assertEqual(call(dict(last,id="b"*32))[0],422)
        self.assertEqual(call(last)[1]["done"],True)
        self.assertEqual(call(first)[0],409)
        info=self.area("GET","fs/stat",q,None)[1]
        cmd=dict(q,action="export",offset=0,size=len(data),stamp=info["stamp"])
        a=call(cmd)[1]
        b=call(dict(cmd,offset=65536))[1]
        self.assertEqual(base64.b64decode(a["data"])+base64.b64decode(b["data"]),data)
        self.assertFalse(a["done"])
        self.assertTrue(b["done"])
        (self.area.root/"图片.png").write_bytes(bytes(len(data)))
        self.assertEqual(call(dict(cmd,offset=65536))[0],409)
        self.assertEqual(call(dict(first,path="/workspace/x",size=8388609))[0],422)
        self.assertEqual(call(dict(first,path="/workspace/../x"))[0],403)
        self.assertEqual(call(dict(first,path="/workspace/new",data="invalid"))[0],422)
        self.assertEqual(call(dict(first,path="/workspace/x",size=0,data=""))[0],422)
        self.assertFalse((self.area.root/"x").exists())
        empty=dict(first,path="/workspace/x",size=0,sha256=hashlib.sha256(b"").hexdigest(),data="")
        self.assertTrue(call(empty)[1]["done"])
        self.assertFalse(self.area.incoming.exists())

    def test_no_escape(self):
        for path in ("../../x","/workspace/../x","/home","/etc","./x","/workspace/a\\b","/workspace/.git/config"):
            self.assertGreaterEqual(self.area("GET","fs/list",dict(path=path),None)[0],400)
        if os.name=="posix":
            (self.area.root/"link").symlink_to(self.root/"public",target_is_directory=True)
            self.assertEqual(self.write("link/options.json","bad")[0],403)

    def test_settings_persist_but_cannot_mutate_security_or_auth(self):
        def change(**items):
            return self.settings("PUT","config",{},dict(changes=items))
        self.assertEqual(change(**{"display.timestamps":True,"agent.max_turns":30})[0],200)
        self.assertEqual(Settings(self.root)("GET","config",{},None)[1]["display"]["timestamps"],True)
        for key in ("security.enabled","terminal.backend","display.script","plugins.enabled","agent.max_turns"):
            self.assertEqual(change(**{key:100000,"display.timestamps":False})[0],403)
        self.assertTrue(self.settings("GET","config",{},None)[1]["display"]["timestamps"])
        self.assertEqual(self.settings("PUT","skills/toggle",{},dict(name="design",enabled=False))[0],200)
        base={"agent":{"max_turns":15},"model":"unchanged","terminal":{"backend":"fixed"}}
        merged=load_overlay(base,self.settings.path)
        self.assertEqual(merged["skills"]["disabled"],["design"])
        self.assertEqual(merged["agent"]["max_turns"],30)
        self.assertEqual(merged["model"],"unchanged")
        self.assertEqual(merged["terminal"]["backend"],"fixed")
        self.assertEqual(self.settings("PUT","skills/toggle",{},dict(name="hermes-agent",enabled=False))[0],403)

    def test_never_accept_mcp_env_or_external_destination(self):
        for params in (dict(url="https://example.invalid"),dict(command="sh",args=["a"],env={"KEY":"abcde"}),
                       dict(command="/bin/shell",args=["private"])):
            self.assertEqual(self.area("POST","mcp/servers",{},dict(name="other",**params))[0],422)
        self.assertEqual(self.area("GET","mcp/servers",{},None)[1]["servers"],[])

    @unittest.skipUnless(sys.platform=="linux" and os.geteuid()!=0,"non-root Linux isolation")
    def test_terminal_with_files_no_host_access_or_network(self):
        def execute(command):
            code,item=self.area("POST","terminal/run",{},dict(command=command))
            self.assertEqual(code,200,item)
            return item
        result=execute("python3 -I -c 'print(6*7)'")
        self.assertEqual(result["output"].strip(),"42",result)
        self.assertTrue(execute("printf 'ok' > summary.md")["ok"])
        self.assertEqual(self.area("GET","fs/read-text",{"path":"summary.md"},None)[1]["text"],"ok")
        for command in ("cat /etc/passwd","cat ../public/options.json","cat /proc/self/status",
                        "python3 -I -c 'import socket; socket.socket()'","printf bad > ../settings.json"):
            self.assertFalse(execute(command)["ok"],command)
        self.assertFalse((self.root/"settings.json").exists())

    @unittest.skipUnless(sys.platform=="linux" and os.geteuid()!=0,"non-root Linux isolation")
    def test_actual_stdio_mcp_lifecycle(self):
        name="xiaotuan-workspace"
        server="mcp/servers/"+name
        def op(verb,path,body=None):
            status,result=self.area(verb,path,{},body)
            self.assertEqual(status,200,result)
            return result
        self.write("notes.txt","one\ntwo\n")
        self.assertFalse(op("GET","mcp/catalog")["entries"][0]["installed"])
        op("POST","mcp/catalog/install",{"name":name})
        self.assertTrue(op("GET","mcp/catalog")["entries"][0]["installed"])
        result=op("POST",server+"/test")
        self.assertTrue(result["ok"],result)
        self.assertEqual(len(result["tools"]),2)
        body={"name":"document_stats","arguments":{"path":"notes.txt"}}
        self.assertEqual(json.loads(op("POST",server+"/call",body)["content"][0]["text"])["lines"],2)
        op("PUT",server+"/enabled",{"enabled":False})
        self.assertEqual(self.area("POST",server+"/call",{},body)[0],409)
        op("PUT",server+"/enabled",{"enabled":True})
        self.assertTrue(op("POST",server+"/test")["ok"])
        for policy in ({"include":[]},{"exclude":["document_stats"]},{"include":["other"]}):
            current=op("GET","config")
            current[name]["tools"]=policy
            op("PUT","mcp/servers",{"servers":current})
            op("POST","mcp/catalog/install",{"name":name})
            self.assertEqual(op("GET","config")[name]["tools"],policy)
            self.assertEqual(self.area("POST",server+"/call",{},body)[0],403)
            self.assertFalse(next(t for t in op("POST",server+"/test")["tools"] if t["name"]=="document_stats")["enabled"])
        self.assertEqual(self.area("PUT",server+"/tools",{},{"tools":{"include":"any"}})[0],422)
        self.assertEqual(self.area("POST",server+"/call",{},body)[0],403)
        op("PUT",server+"/tools",{"tools":{"include":["document_stats"],"exclude":["document_stats"]}})
        self.assertTrue(op("POST",server+"/call",body)["ok"])
        op("PUT",server+"/tools",{"enabled":[]})
        self.assertEqual(op("GET","config")[name]["tools"],{"include":[]})
        self.assertEqual(self.area("POST",server+"/call",{},body)[0],403)
        op("DELETE",server)
        self.assertEqual(op("GET","mcp/servers")["servers"],[])

    def test_worktree_porcelain_versions_keep_identical_paths_and_flags(self):
        from unittest.mock import patch
        root = self.area.root
        folder = root/"topic 甲"
        folder.mkdir()
        data = (f"worktree {root}\0HEAD abc\0branch refs/heads/main\0\0"
                f"worktree {folder}\0HEAD def\0detached\0locked by owner\0\0")
        with patch.object(self.area,"git_run",return_value=(0,data)) as git:
            current = self.area.worktrees(root)
            self.assertEqual(git.call_count, 1)
        with patch.object(self.area,"git_run",side_effect=[(129,"unknown switch"),(0,data.replace("\0","\n"))]) as git:
            self.assertEqual(self.area.worktrees(root), current)
            self.assertEqual(git.call_args.args[1], ["worktree","list","--porcelain"])
        self.assertEqual(current[1]["path"], "/workspace/topic 甲")
        self.assertTrue(current[1]["locked"] and current[1]["detached"])
        for data in (f"worktree {root}\nextra\nHEAD abc\n",f"worktree {root}\nworktree {folder}\n"):
            with patch.object(self.area,"git_run",side_effect=[(129,""),(0,data)]), self.assertRaises(ValueError):
                self.area.worktrees(root)

    @unittest.skipUnless(sys.platform=="linux" and os.geteuid()!=0 and shutil.which("git"),"Linux git sandbox")
    def test_git_status_and_commit_offline(self):
        self.write("todo.md","draft")
        start=self.area("POST","terminal/run",{},dict(command="git init -q -b main && git config user.name test && git config user.email test@example.invalid"))
        self.assertEqual(start[0],200)
        self.assertTrue(start[1]["ok"],start[1])
        root=dict(path="/workspace")
        status,info=self.area("GET","git/status",root,None)
        self.assertEqual(status,200,info)
        self.assertEqual(info["untracked"],1)
        self.assertEqual(self.area("POST","git/review/stage",{},dict(root,file="todo.md"))[0],200)
        self.assertEqual(self.area("GET","git/status",root,None)[1]["staged"],1)
        self.assertEqual(self.area("POST","git/review/commit",{},dict(root,message="test"))[0],200)
        self.assertEqual(self.area("GET","git/status",root,None)[1]["changed"],0)
        self.assertEqual(self.area("GET","git/branches",root,None)[1]["branches"][0]["name"],"main")
        def change(action,**kwargs):
            return self.area("POST","git/worktree/"+action,{},dict(root,**kwargs))
        for name in ("../escape","/tmp","..",".git","a/b"):
            self.assertNotEqual(change("add",name=name)[0],200)
        for branch in ("--config","../branch","ab..cd"):
            self.assertNotEqual(change("add",branch=branch)[0],200)
        status,item=change("add",name="测试",branch="topic/a",base="main")
        self.assertEqual(status,200,item)
        self.assertEqual(item,{"path":"/workspace/.worktrees/测试","branch":"topic/a","repoRoot":"/workspace"})
        self.assertEqual(change("add",existingBranch="topic/a")[1],item)
        self.assertEqual(self.area("GET","git/status",root,None)[1]["changed"],0)
        self.assertEqual(self.area("GET","git/worktrees",root,None)[1]["worktrees"][1]["path"],item["path"])
        self.assertTrue(self.area("GET","git/branches",root,None)[1]["branches"][1]["checkedOut"])
        self.assertEqual(change("remove",worktreePath="/workspace",force=True)[0],403)
        self.assertEqual(change("remove",worktreePath="/workspace/todo.md")[0],403)
        self.assertEqual(change("remove",worktreePath=item["path"],force="yes")[0],422)
        self.assertEqual(change("remove",worktreePath=item["path"]),[200,{"removed":item["path"]}])
        self.assertEqual(len(self.area("GET","git/worktrees",root,None)[1]["worktrees"]),1)
        status,item=change("add",existingBranch="topic/a")
        self.assertEqual(status,200,item)
        self.assertEqual(self.area("POST","fs/write-text",{},dict(path=item["path"]+"/new",content="test",create=True))[0],200)
        self.assertNotEqual(change("remove",worktreePath=item["path"])[0],200)
        self.assertEqual(change("remove",worktreePath=item["path"],force=True)[0],200)


if __name__=="__main__":
    unittest.main()
