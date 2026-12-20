"""Live, network-isolated check. No credentials, providers or user material."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
from uuid import uuid4

from security.browser import Browser,Form
from security.browser_contract import TRIAL_DOC
from security.deliveries import FORM
from security.risk import Risk
from security.service import SecurityService
from security.sources import catalogue,SourceReader,source_digest

CATALOGUE=Path(__file__).with_name("sources.browser.json")
RUNTIME=("/opt/pw/playwright/driver/node","/opt/pw/playwright/driver/package","/usr/lib/chromium/chromium")


def expected(ok,step):
    if not ok:
        raise RuntimeError(step)


def count(form):
    with closing(sqlite3.connect(form.path)) as db:
        return db.execute("SELECT count(*) FROM receipts").fetchone()[0]


def action(s,report,decision):
    p=s.propose("a","desk",dict(connector=FORM,report_id=report["id"],operation_id=uuid4().hex))
    s.decide("a","web",p["id"],dict(decision=decision,operation_id=uuid4().hex,
             intent_hash=p["intent_hash"],confirm_connector=FORM))
    return p


def demo(path):
    tick=time.monotonic()
    browser=Browser("a",*RUNTIME)
    reader=SourceReader(catalogue(CATALOGUE),browser=browser.read)
    form=Form(path/"received.db",browser)
    s=SecurityService(path/"policy.db",tools={"reference":reader},deliveries={FORM:form},detector=Risk())
    for device in ("web","desk"):
        s.register_device("a",device)
    w=s.tools
    source=reader.sources["schedule"]
    key=w.prepare("a","desk","request",{"source_id":"schedule","source_digest":source_digest(source)},
                  "main","查看演练日程，准备报告")
    w.start("a",key,"sid","attempt","child")
    value=w.invoke("a","sid","pa_read_source",{})
    print("read_ms",round((time.monotonic()-tick)*1000),"source",value["sha256"],flush=True)
    text=value["text"]
    other=Browser("b",*RUNTIME)
    expected(other.read(source,TRIAL_DOC)==(text,False),"fresh browser")
    report=w.invoke("a","sid","pa_create_report",{"name":"进展.md","text":"项目交付核对\r\n"+text})
    w.finish("a",key,"attempt")
    expected(w.summaries("a","web",["request"])["request"]["citation"]["sha256"]==value["sha256"],"citation")
    browser.fill({"subject":"交付检查","body":text})
    denied=action(s,report,"reject")
    s.run_once()
    expected(s.approval("a",denied["id"])["status"]=="rejected" and count(form)==0,"denied")
    altered=action(s,report,"approve")
    real=form.public
    form.public=lambda account:dict(real(account),form_version="changed")
    s.run_once()
    expected(s.approval("a",altered["id"])["status"]=="invalidated" and count(form)==0,"changed")
    form.public=real
    ok=action(s,report,"approve")
    s.run_once()
    s.run_once()
    result=s.approval("a",ok["id"])
    expected(result["status"]=="completed" and count(form)==1,"exactly once: "+result["status"])
    print(json.dumps(dict(profiles=2,denied=0,changed=0,submitted=count(form),status=result["status"],
           report=report["sha256"],receipt=result["receipt"],elapsed_ms=round((time.monotonic()-tick)*1000))))


if __name__=="__main__":
    expected(os.getuid()>0,"non-root only")
    with tempfile.TemporaryDirectory() as tmp:
        demo(Path(tmp))
