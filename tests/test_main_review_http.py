"""Exercise the same inbox and timeline endpoints as the desktop, on a synthetic ledger."""
import http.client
import json
import os
import secrets
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from engine import Engine
from server import make_server
from store import Store


class MainReviewHttp(unittest.TestCase):
    wait_seconds = 5

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = datetime(2026, 12, 10, 8, tzinfo=timezone.utc)
        ledger_clock = patch("store.timestamp", side_effect=lambda: self.now.isoformat())
        ledger_clock.start()
        self.addCleanup(ledger_clock.stop)
        self.store = Store(Path(tmp.name) / "ledger.sqlite")
        worker = Mock(spec=["run"])
        worker.run.return_value = "周报通常包括进展、风险和下一步。"
        self.engine = Engine(self.store, worker, clock=lambda: self.now, inline_routing=True)
        env = patch.dict(os.environ, {"PA_ROUTER_MODEL": "", "PA_ROUTER_URL": ""})
        env.start()
        self.addCleanup(env.stop)
        http = make_server(("127.0.0.1", 0), self.store, self.engine, {"qa":"fixture-token"}, Path(tmp.name))
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        self.address = http.server_address
        self.cookie = ""
        self.api("login", {"token":"fixture-token"})
        self.main = self.api("workspace/open", {})["main_id"]

    def api(self, path, payload=None):
        conn = http.client.HTTPConnection(*self.address, timeout=5)
        try:
            conn.request("GET" if payload is None else "POST", "/v1/" + path,
                         None if payload is None else json.dumps(payload),
                         {"Content-Type":"application/json", "Cookie":self.cookie})
            resp = conn.getresponse()
            if resp.getheader("Set-Cookie"):
                self.cookie = resp.getheader("Set-Cookie").split(";")[0]
            data = json.loads(resp.read())
            self.assertIn(resp.status,(200,202),data)
            return data
        finally:
            conn.close()

    def submit(self, key, text):
        self.api("requests", {"entry_id":self.main,"client_request_id":key,"text":text,"timezone":"Asia/Shanghai"})
        job = self.engine.claim()
        self.assertIsNotNone(job)
        self.engine.execute(job)
        receipt, = self.api("requests/"+key)["dispatches"]
        self.assertEqual(receipt["status"],"completed")
        return receipt

    def history(self, title, messages):
        cid = self.store.create("qa",title)["id"]
        self.store.apply_history("qa",cid,[
            {"id":str(i),"role":role,"text":text,"created_at":f"2026-12-09T08:{i:02}:00Z"}
            for i,(role,text) in enumerate(messages)], "done")
        return cid

    def test_continuous_main_submissions_route_and_return_to_their_own_messages(self):
        invite = "写一份周末桌游邀请"
        budget = "列一份差旅预算清单"
        revision = "把刚才的邀请写短一点"
        nonce = secrets.token_hex(8)
        started, release = threading.Event(), threading.Event()
        drafts = {}

        def run(account, target, attempt, text):
            if text == invite:
                started.set()
                if not release.wait(3 * self.wait_seconds):
                    raise TimeoutError("invitation not released")
                drafts[target] = nonce
                return "邀请初稿 " + nonce
            if text == revision:
                return "短邀请 " + drafts[target]
            if text == budget:
                return "差旅预算清单"
            raise ValueError(text)

        self.engine.backend.run.side_effect = run
        self.engine.inline_routing = False
        self.engine.start()
        self.addCleanup(self.engine.stop)
        self.addCleanup(release.set)

        def send(key, text):
            return self.api("requests", {"entry_id":self.main, "client_request_id":key, "text":text})

        def wait_for(key, status):
            deadline = time.monotonic() + self.wait_seconds
            while time.monotonic() < deadline:
                parts = self.api("requests/" + key)["dispatches"]
                if parts and parts[0]["status"] == status:
                    return parts[0]
                time.sleep(.02)
            self.fail(f"{key} did not reach {status}: {parts}")

        send("invitation", invite)
        self.assertTrue(started.wait(self.wait_seconds))
        send("budget", budget)
        send("shorten", revision)
        # Replaying a lost acknowledgement must preserve its position and identity.
        send("shorten", revision)
        independent = wait_for("budget", "completed")
        original = wait_for("invitation", "running")
        pending = wait_for("shorten", "queued")
        self.assertEqual((original["action"], independent["action"], pending["action"]),
                         ("new", "new", "existing"))
        self.assertNotEqual(original["target_id"], independent["target_id"])
        self.assertEqual(original["target_id"], pending["target_id"])
        invite_id, budget_id = original["target_id"], independent["target_id"]
        def assert_inbox(order, unread):
            workspace = self.api("workspace/open", {})
            self.assertEqual(workspace["recent_ids"], [self.main, *order])
            self.assertEqual({c["id"] for c in workspace["conversations"] if c["unread"]}, unread)

        assert_inbox([budget_id, invite_id], {budget_id})
        release.set()
        wait_for("shorten", "completed")
        rows = self.api("conversations/" + self.main + "/timeline")["items"]
        self.assertEqual([r["request_id"] for r in rows if r["role"] == "user"],
                         ["invitation", "budget", "shorten"])
        results = {r["request_id"]:r["dispatch"]["result_preview"] for r in rows if r.get("dispatch")}
        self.assertEqual(results, {"invitation":"邀请初稿 " + nonce, "budget":"差旅预算清单",
                                   "shorten":"短邀请 " + nonce})
        assert_inbox([invite_id, budget_id], {invite_id, budget_id})
        answer, = [r for r in self.api("conversations/"+budget_id+"/timeline")["items"]
                   if r.get("result_seq")]
        self.api("conversations/"+budget_id+"/read", {"result_seq":answer["result_seq"]})
        assert_inbox([invite_id, budget_id], {invite_id})

    def test_recap_includes_folded_and_archived_evidence_for_owner_only(self):
        from store import Error
        folded = self.history("差旅核销", [("user","我已完成杭州差旅核销。")])
        archived = self.history("合同评审", [("user","我已完成合同评审。")])
        self.store.patch("qa", archived, 1, archived=True)
        for i in range(16):
            self.store.create("qa", "近期事项 " + str(i))
        recent = self.api("workspace/open", {})["recent_ids"]
        self.assertTrue({folded, archived}.isdisjoint(recent))
        for key in ("week-one", "week-two"):
            report = self.submit(key, "这周我都做了什么？")
            evidence = [self.api("sources/"+sid) for sid in report["sources"]]
            self.assertEqual({r["conversation_id"] for r in evidence}, {folded, archived})
            self.assertEqual({item["title"] for item in report["topics"]}, {"差旅核销","合同评审"})
            for sid in [report["result_id"], *report["sources"]]:
                with self.assertRaises(Error):
                    self.store.source("second", sid)
        self.assertEqual(self.store.search_conversations("second", "核销")["total"], 0)

    def test_two_clients_share_read_cursor_pins_and_search_without_reading_preview(self):
        from urllib.parse import urlencode
        receipt = self.submit("hello-inbox", "你好")
        target = receipt["target_id"]
        main_page = self.api("conversations/"+self.main+"/timeline")
        self.assertTrue(any(row.get("dispatch",{}).get("id")==receipt["id"] for row in main_page["items"]))
        def directory():
            return {row["id"]:row for row in self.api("workspace/open",{})["conversations"]}
        self.assertTrue(directory()[target]["unread"])
        first_cookie = self.cookie
        self.cookie = ""
        self.api("login",{"token":"fixture-token"})
        results = self.api("conversations/search?"+urlencode({"q":"你好","limit":10,"offset":0}))
        self.assertIn(target,[row["id"] for row in results["conversations"]])
        timeline = self.api("conversations/"+target+"/timeline")["items"]
        seq, = [row["result_seq"] for row in timeline if row.get("result_seq")]
        self.api("conversations/"+target+"/read",{"result_seq":seq})
        self.api("workspace/pins",{"ids":[target]})
        self.cookie = first_cookie
        self.assertFalse(directory()[target]["unread"])
        self.assertEqual(self.api("workspace/open",{})["pinned_ids"],[target])

    def test_advice_uses_other_without_reviewing_conversations(self):
        before = self.api("workspace/open", {})["conversations"]
        receipt = self.submit("advice","我的周报模板应该有哪些栏目？")
        self.assertEqual(receipt["action"],"direct")
        self.assertIn("风险", receipt["result"])
        self.assertFalse(receipt["sources"])
        added = [c for c in self.api("workspace/open", {})["conversations"] if c["id"] not in {b["id"] for b in before}]
        self.assertEqual([(c["id"],c["purpose"]) for c in added],[(receipt["target_id"],"other")])

    def test_recap_uses_child_evidence_and_keeps_unfinished_work(self):
        blocked = "由于缺少日期，我无法起草邀请。请先告诉我日期。"
        complete = "我已经完成预算初稿。"
        pending = "下周准备送交财务复核。"
        invitation = self.history("客户活动邀请",[("assistant",blocked)])
        budget = self.history("预算评审",[("user",complete),("user",pending)])
        receipt = self.submit("review","这周我做了什么？")
        self.assertEqual(receipt["action"],"summary")
        timeline = self.api("conversations/"+self.main+"/timeline")
        card, = [row["dispatch"] for row in timeline["items"] if row.get("dispatch")]
        self.assertEqual(card["id"],receipt["id"])
        self.assertTrue(card["result_preview"])
        self.assertEqual(card["result"],card["result_preview"])
        self.assertLessEqual(len(card["result"]),180)
        self.assertIn("预算评审",card["result"])
        self.assertNotRegex(card["result"],r"\[来源|用户：|助理：")
        timeline = self.api("conversations/"+receipt["target_id"]+"/timeline")
        card, = [row["dispatch"] for row in timeline["items"] if row.get("dispatch")]
        self.assertEqual(card["topics"],receipt["topics"])
        topics = {item["title"]:item for item in card["topics"]}
        invite = topics["客户活动邀请"]
        self.assertIn("日期",invite["outcome"])
        self.assertNotRegex(invite["outcome"],r"写好|已起草|已发送|已生成")
        item = topics["预算评审"]
        for word in ("初稿","下周","财务","复核"):
            self.assertIn(word,item["outcome"])
        for topic, cid, facts in [(invite,invitation,{blocked}), (item,budget,{complete,pending})]:
            rows = [self.api("sources/"+card["sources"][ref-1]) for ref in topic["refs"]]
            self.assertEqual({r["conversation_id"] for r in rows},{cid})
            self.assertEqual({r["text"] for r in rows},facts)

    def test_timeline_keeps_late_followup_and_distinguishes_examples_from_delivery(self):
        budget = ("我已经完成预算初稿。里面按部门列了今年实际支出和明年预计成本，采购费用按已收到的报价估算，"
                  "运维费用按现有合同计入，市场活动预留了场地和交通的支出，其他项目也都注明了估算依据。"
                  "下一步是拿给财务复核。")
        style = "你是想用朋友之间那种‘周五来一局？’的语气吗？"
        retry = "周回顾刚才没发出去，重试后群里已经收到了。"
        self.history("预算", [("user", budget)])
        self.history("活动邀请", [("assistant", style)])
        self.history("发送周报", [("user", retry)])
        receipt = self.submit("followups", "这周我做了什么？")
        timeline = self.api("conversations/"+receipt["target_id"]+"/timeline")
        card, = [row["dispatch"] for row in timeline["items"] if row.get("dispatch")]
        self.assertEqual(card["topics"], receipt["topics"])
        outcomes = {item["title"]:item["outcome"] for item in card["topics"]}
        self.assertIn("预算初稿",outcomes["预算"])
        self.assertIn("财务复核",outcomes["预算"])
        self.assertNotIn("草稿",outcomes.get("活动邀请",""))
        self.assertIn("收到",outcomes["发送周报"])
        self.assertNotIn("没有找到已完成记录",card["result"])

    def test_old_recap_with_mixed_progress_does_not_display_a_contradictory_footer(self):
        text = "预算初稿我整理完了，下一步是拿给财务复核。"
        self.history("预算评审",[("user",text)])
        receipt = self.submit("legacy","这周我做了什么？")
        self.assertEqual(len(receipt["sources"]),1)
        saved = ("会话回顾 · 2026-12-07 至 2026-12-10 16:00（Asia/Shanghai）\n\n"
                 "讨论、计划与更正\n- 12-09 16:00 · 用户："+text+" [来源 1]\n\n"
                 "这段时间的会话里没有找到已完成记录。")
        with self.store.tx(True) as db:
            db.execute("UPDATE records SET text=? WHERE account=? AND id=?",(saved,"qa",receipt["result_id"]))
        timeline = self.api("conversations/"+receipt["target_id"]+"/timeline")
        card, = [row["dispatch"] for row in timeline["items"] if row.get("dispatch")]
        self.assertNotIn("没有找到已完成记录",card["result"])
        self.assertIn("预算初稿",card["topics"][0]["outcome"])
        self.assertIn("财务复核",card["topics"][0]["outcome"])
        self.assertEqual(card["sources"],receipt["sources"])
        self.assertEqual(self.store.source("qa",receipt["result_id"])["text"],saved)

    def test_shortened_journal_row_keeps_the_followup_from_its_full_source(self):
        text = "我已经完成预算初稿。" + "预算说明附在各部门的表格里。" * 50 + "下周准备送交财务复核。"
        self.history("预算初稿", [("user",text)])
        card = self.submit("long-record", "这周我做了什么？")
        self.assertIn("原文节选",card["result"])
        topic, = card["topics"]
        self.assertIn("下周准备送交财务复核",topic["outcome"])
        source_id = card["sources"][topic["refs"][0]-1]
        self.assertEqual(self.api("sources/"+source_id)["text"],text)
