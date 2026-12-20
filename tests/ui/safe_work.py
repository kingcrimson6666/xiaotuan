"""Real HTTP + engine + ledger, synthetic model. No credentials or files outside the fixture."""
from pathlib import Path
import os
import secrets
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from engine import Engine
from security.materials import tool_job
from security.service import SecurityService
from security.trial_sink import Capture
from security.deliveries import CAPTURE
from security.risk import Risk
from security.sources import Source,SourceReader
from unittest.mock import patch
from store import Store
from server import make_server


class ToolFixture:
    def __init__(self,store,authority):
        self.store = store
        self.tools = authority.tools

    def run(self,account,child,attempt,text):
        with self.store.tx() as db:
            params=db.execute("""SELECT params FROM requests r JOIN dispatches d ON
                      (r.account,r.id)=(d.account,d.request_id) WHERE d.account=? AND d.submission_id=?""",
                      (account,attempt)).fetchone()[0]
        key=tool_job(params)
        if not key:
            return "你好。"
        permit=self.tools.start(account,key,child,attempt,child)
        try:
            if "pa_read_source" in permit["tools"]:
                assert self.tools.invoke(account,child,"pa_read_source",{})["text"]=="Project 18"
            source = self.tools.invoke(account,child,"pa_read_file",{"offset":0})
            assert "18" in source["text"]
            self.tools.invoke(account,child,"pa_create_report",{
                "name":"项目进展.md","text":"# 项目进展\n已完成 18 项，另有 2 项待复核。\n"})
            return "已完成 18 项，另有 2 项待复核。报告已保存。"
        finally:
            self.tools.finish(account,key,attempt)


def run(tmp):
    store=Store(tmp/"workspace.sqlite")
    reader=SourceReader({"doc":Source("doc","项目日程","https://example.com/")})
    sec=SecurityService(tmp/"audit.sqlite",tools={"reference":reader},
                        deliveries={CAPTURE:Capture(tmp/"capture.sqlite","demo")},detector=Risk())
    account="demo"
    credential=secrets.token_hex(28)
    router=lambda text, _: [{"action":"new","text":text,"title":"本周项目进展"}]
    engine=Engine(store,ToolFixture(store,sec),router=router)
    server=make_server(("127.0.0.1",0),store,engine,{account:secrets.token_hex(28)},ROOT/"static",
                       security=sec,device_tokens=[dict(account=account,device_id="qa",token=credential)],
                       tool_accounts=[account])
    threading.Thread(target=server.serve_forever,daemon=True).start()
    engine.start()
    done=threading.Event()
    def receiver():
        while not done.wait(.1):
            sec.run_once()
    t=threading.Thread(target=receiver,daemon=True)
    t.start()
    try:
        env=dict(os.environ,QA_URL="http://127.0.0.1:"+str(server.server_port),QA_KEY=credential)
        subprocess.run(["node",str(Path(__file__).with_suffix(".cjs"))],env=env,check=True,timeout=120)
    finally:
        done.set()
        t.join(3)
        server.shutdown()
        server.server_close()
        engine.stop()


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as name:
        with patch("security.sources.fetch_bytes",return_value=b"<main>Project 18</main>"):
            run(Path(name))
