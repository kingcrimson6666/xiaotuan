"""Local contract checks. Live Chromium runs separately in a private mount and network."""
import base64
import os
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

from deploy.security.probe_browser import CATALOGUE,action,count
from security.browser import Browser,Form,read_adapter
from security.browser_contract import FORM_PAGE,FORM_VERSION,TRIAL_DOC
from security.contracts import SecurityError,fingerprint
from security.deliveries import FORM
from security.risk import Risk
from security.service import SecurityService
from security.sources import SourceReader,catalogue,source_digest
from test_safe_outlook import report


class BrowserContracts(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        self.site=catalogue(CATALOGUE)
        self.doc=self.site["schedule"]
        self.clock=1770000000
        self.b=Browser("a",root,root,root)
        self.b._run=Mock(return_value={"text":"周五 14:30 松林厅","blocked":1,"truncated":False})
        self.form=Form(root/"receipt.sqlite",self.b,clock=lambda:self.clock)
        self.s=SecurityService(root/"approval.sqlite",tools=True,detector=Risk(),clock=lambda:self.clock,
                               deliveries={FORM:self.form})
        for d in ("desk","web"):
            self.s.register_device("a",d)
        self.report=report(self.s,"项目回顾\r\n已交付。")

    def test_origin_is_pinned_before_any_network_or_render(self):
        net=Mock(side_effect=AssertionError("unexpected network"))
        ref=SourceReader(self.site,connect=net,browser=self.b.read)
        key=source_digest(self.doc)
        with self.assertRaises(SecurityError):
            ref("schedule","stale")
        with self.assertRaises(SecurityError):
            SourceReader(self.site,connect=net)("schedule",key)
        self.b._run.assert_not_called()
        self.assertTrue(ref("schedule",key)["text"].endswith("松林厅"))
        self.b._run.assert_called_once()
        net.assert_not_called()
        with self.assertRaises(SecurityError):
            self.b.read(self.doc,TRIAL_DOC+b"<p>changed</p>")
        self.b._run.return_value["blocked"]=0
        with self.assertRaises(SecurityError):
            ref("schedule",key)

    def test_reader_has_no_submission_or_script_endpoint(self):
        req=dict(source="schedule",digest=source_digest(self.doc),
                 document=base64.b64encode(TRIAL_DOC).decode())
        for bad in (dict(kind="submit"),dict(url=FORM_PAGE),dict(script="go"),dict(cookie="test"),
                    dict(digest="stale"),dict(source="example"),dict(document="")):
            with self.assertRaises(SecurityError):
                read_adapter(self.site,self.b,dict(req,**bad))
        self.b._run.assert_not_called()
        self.assertIn("松林厅",read_adapter(self.site,self.b,req)["text"])

    def test_declined_or_modified_form_never_opens_the_submit_driver(self):
        denied=action(self.s,self.report,"reject")
        self.s.run_once()
        self.assertEqual(self.s.approval("a",denied["id"])["status"],"rejected")
        changed=action(self.s,self.report,"approve")
        old=self.form.public("a")
        with patch.object(self.form,"public",return_value=dict(old,address=FORM_PAGE+"other")):
            self.s.run_once()
        self.assertEqual(self.s.approval("a",changed["id"])["status"],"invalidated")
        self.assertEqual(count(self.form),0)
        self.b._run.assert_not_called()

    def test_field_binding_one_receipt_and_expiry(self):
        proposal=action(self.s,self.report,"approve")
        exec_id,intent,(ticket,blob)=self.s._claim()
        self.assertEqual(intent["body"],"项目回顾\n已交付。")
        self.assertEqual(intent["form_version"],FORM_VERSION)
        for field in ("body","subject","form_version","recipient","sender_address","credential_ref"):
            other=deepcopy(ticket)
            other["intent"][field]+="X"
            other["digest"]=fingerprint(other["intent"])
            with self.assertRaises(SecurityError):
                self.form.submit(exec_id,other,blob)
        with self.assertRaises(SecurityError):
            self.form.public("b")
        fields={name:intent[name] for name in ("subject","body")}
        with self.assertRaises(SecurityError):
            self.form._accept(exec_id,ticket,dict(fields,extra="X"))
        self.assertEqual(count(self.form),0)
        self.form._accept(exec_id,ticket,fields)
        self.assertEqual(self.form.submit(exec_id,ticket,blob),exec_id)
        self.b._run.assert_not_called()
        self.clock=ticket["expires"]
        with self.assertRaises(SecurityError):
            self.form.submit(exec_id,ticket,blob)
        self.s.run_once()
        self.assertEqual(self.s.approval("a",proposal["id"])["status"],"completed")
        self.assertEqual(count(self.form),1)

    def test_stale_unsubmitted_or_unacknowledged_form_is_not_completed(self):
        p=action(self.s,self.report,"approve")
        with patch.object(self.form,"submit",side_effect=TimeoutError()) as submit:
            for _ in range(5):
                self.s.run_once()
        self.assertEqual(submit.call_count,1)
        self.assertEqual(self.s.approval("a",p["id"])["status"],"unknown")
        self.assertEqual(count(self.form),0)

    def test_disposable_environment_never_forwards_application_secrets(self):
        cmd=Mock()
        cmd.communicate.return_value=(b'{"pages":1,"filled":true,"submitted":false}',b'')
        cmd.returncode=0
        with patch.dict(os.environ,{"PERSONAL_KEY":"private","HTTPS_PROXY":"http://untrusted.invalid"}), \
             patch("security.browser.subprocess.Popen",return_value=cmd) as launcher:
            Browser._run(self.b,{"kind":"preview","url":FORM_PAGE})
        opts=launcher.call_args.kwargs
        self.assertNotIn("PERSONAL_KEY",opts["env"])
        self.assertNotIn("HTTPS_PROXY",opts["env"])
        self.assertFalse(Path(opts["cwd"]).exists())
        self.assertTrue(opts["close_fds"])
