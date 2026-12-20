"""Exercise the real product HTTP and SQLite authority with synthetic devices."""

import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

from security.contracts import SecurityError
from security.service import SecurityService
from server import make_server


class HttpApprovalFlow(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.security = SecurityService(Path(folder.name) / "authority.sqlite")
        self.keys = {device: "synthetic-device-" + str(i) * 40
                     for i, device in enumerate(("desktop", "web", "other"), 1)}
        descriptors = [{"account": "b" if name == "other" else "a", "device_id": name, "token": key}
                       for name, key in self.keys.items()]
        self.app = make_server(("127.0.0.1", 0), None, None, {"a": "master-a", "b": "master-b"}, Path("static"),
                               security=self.security, device_tokens=descriptors)
        thread = threading.Thread(target=self.app.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.app.server_close)
        self.addCleanup(self.app.shutdown)
        self.cookies = {device: self.request("login", body={"token": token})[2]
                        for device, token in self.keys.items()}

    def request(self, route, device=None, body=None):
        connection = http.client.HTTPConnection(*self.app.server_address, timeout=5)
        headers = {"Content-Type": "application/json"}
        if device:
            headers["Cookie"] = self.cookies[device]
        try:
            connection.request("GET" if body is None else "POST", "/v1/" + route,
                               json.dumps(body) if body is not None else None, headers)
            result = connection.getresponse()
            return result.status, json.loads(result.read()), result.getheader("Set-Cookie", "").split(";", 1)[0]
        finally:
            connection.close()

    def test_latest_page_preserves_pending_actions_and_stable_history(self):
        def propose(i):
            return self.security.propose("a","desktop",dict(recipient="qa@example.test",subject=f"预算-{i}",
                body="仅详情显示",purpose="模拟分页",attachments=[],operation_id=f"draft-{i}"))
        first = propose(0)
        for i in range(1,101):
            row = propose(i)
            self.security.decide("a","web",row["id"],dict(decision="reject",operation_id=f"deny-{i}",
                                                         intent_hash=row["intent_hash"]))
        latest = propose(101)
        status, page, _ = self.request("security/approvals?before=0","web")
        self.assertEqual(status,200)
        self.assertEqual(page["approvals"][0]["id"],latest["id"])
        self.assertEqual(len(page["approvals"]),100)
        self.assertEqual([r["id"] for r in page["pending"]],[first["id"]])
        self.assertEqual(page["pending_count"],2)
        self.assertNotIn("仅详情显示",str(page))
        events = self.request("security/activity?before=0&limit=2","web")[1]
        self.assertEqual(events["events"][0]["action_id"],latest["id"])
        self.assertGreater(events["events"][0]["sequence"], events["cursor"])
        propose(102)
        older = self.request(f'security/approvals?before={page["cursor"]}',"web")[1]
        self.assertEqual([r["subject"] for r in older["approvals"]],["预算-1","预算-0"])
        self.assertEqual(older["cursor"],0)
        prior = self.request(f'security/activity?before={events["cursor"]}&limit=2',"web")[1]
        self.assertLess(prior["events"][0]["sequence"],events["cursor"])
        self.security.decide("a","web",first["id"],dict(decision="reject",operation_id="deny-first",
                                                       intent_hash=first["intent_hash"]))
        fresh = self.request("security/approvals?before=0","desktop")[1]
        self.assertEqual([(item["id"],item["status"]) for item in fresh["updates"]],[(first["id"],"rejected")])
        self.assertNotIn("仅详情显示",str(fresh))
        self.assertFalse(fresh["pending"])
        self.assertEqual(fresh["pending_count"],2)
        self.assertLessEqual(fresh["updates_since"],page["revision"])
        self.assertGreater(fresh["revision"],page["revision"])
        missed = self.request("security/approvals?before=0&limit=1","web")[1]
        self.assertGreater(missed["updates_since"],page["revision"])
        self.assertEqual(missed["updates"][0]["id"],first["id"])
        for route, name in [("approvals","approvals"),("activity","events")]:
            route = "security/" + route
            other = self.request(route+"?before=0","other")[1]
            self.assertFalse(other[name] or other.get("pending") or other.get("updates"))
            for query in ("before=-1","before=1&after=1","before=0&before=1","before=bad"):
                self.assertEqual(self.request(route+"?"+query,"web")[0],400)
        legacy = self.request("security/approvals?after=0&limit=1","web")[1]
        self.assertEqual(legacy["approvals"][0]["id"],first["id"])
        self.assertEqual(self.request(f'security/approvals?after={legacy["cursor"]}&limit=1',
                                      "web")[1]["approvals"][0]["subject"],"预算-1")

    def test_other_device_approves_exact_preview_and_observes_one_receipt(self):
        draft = {"recipient": "synthetic@example.test", "subject": "Isolated fixture",
                 "body": "Draft for the approved test.", "purpose": "Mock workflow",
                 "attachments": [], "operation_id": "draft-1"}
        status, action, _ = self.request("security/proposals", "desktop", draft)
        self.assertEqual((status, action["status"]), (201, "pending"))
        route = f"security/approvals/{action['id']}"
        self.assertEqual(self.request(route, "other")[0], 404)
        self.assertEqual(self.request("security/approvals", "other")[1]["approvals"], [])
        status, preview, _ = self.request(route, "web")
        self.assertEqual((status, preview["body"], preview["recipient"]), (200, draft["body"], draft["recipient"]))
        self.security.run_once()
        self.assertIsNone(self.request(route, "desktop")[1]["receipt"])
        decision = {"decision": "approve", "operation_id": "approval-1", "intent_hash": preview["intent_hash"]}
        self.assertEqual(self.request(route + "/decision", "web", decision)[0], 200)
        self.security.run_once()
        self.assertEqual(self.request(route + "/decision", "web", decision)[0], 200)
        self.security.run_once()
        state = self.request(route, "desktop")[1]
        self.assertEqual(state["status"], "completed")
        self.assertTrue(state["receipt"])
        events = self.request("security/activity", "desktop")[1]["events"]
        self.assertEqual(sum(event["kind"] == "completed" for event in events), 1)
        self.assertNotIn(draft["body"], json.dumps(events))

        status, _, _ = self.request("security/controls", "web", {"action": "revoke_device",
                                                                 "target_id": "desktop", "operation_id": "rv-1"})
        self.assertEqual(status, 200)
        for read in (lambda: self.security.approval("a", action["id"], device="desktop"),
                     lambda: self.security.list_approvals("a", device="desktop"),
                     lambda: self.security.activity("a", device="desktop")):
            with self.assertRaises(SecurityError) as denied:
                read()
            self.assertEqual(denied.exception.status, 403)
