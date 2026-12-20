"""Phase-one A01–A13 acceptance at the product service boundary.

Tests use independent SQLite databases, the production router and summarizer, and a
controlled worker. No upstream models, shells, or external services are required.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from engine import Engine
from intelligence import route
from store import Error, Store


class Worker:
    def __init__(self):
        self.calls = []
        self.waiting = threading.Event()
        self.release = threading.Event()

    def run(self, account, target, submission, text):
        self.calls.append((account, target, submission, text))
        if text == "慢任务" and not self.waiting.is_set():
            self.waiting.set()
            if not self.release.wait(6):
                raise TimeoutError("测试控制器未释放慢回合")
        return "预算评审草稿第1版" if text == "请准备预算评审草稿" else "已收到消息。"


class Acceptance(unittest.TestCase):
    def setUp(self):
        config = patch.dict(os.environ, {"PA_ROUTER_URL": "", "PA_ROUTER_MODEL": ""})
        config.start()
        self.addCleanup(config.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db_path = Path(temp.name) / "acceptance.db"
        self.at("2026-12-11T10:00:00Z")
        wall = patch("store.timestamp", side_effect=lambda: self.clock.isoformat())
        wall.start()
        self.addCleanup(wall.stop)
        self.store = Store(self.db_path)
        self.worker = Worker()
        self.engine = Engine(self.store, self.worker, workers=2, clock=lambda: self.clock)
        self.addCleanup(self.engine.stop)
        self.addCleanup(self.worker.release.set)

    def at(self, date):
        self.clock = datetime.fromisoformat(date.replace("Z", "+00:00")).astimezone(timezone.utc)

    @property
    def main(self):
        return self.store.open("甲")["main_id"]

    def child(self, title, account="甲"):
        return self.store.create(account, title)["id"]

    def conversation(self, cid, account="甲"):
        return next(c for c in self.store.open(account)["conversations"] if c["id"] == cid)

    def archive(self, cid, value=True):
        return self.store.patch("甲", cid, self.conversation(cid)["version"], archived=value)

    def send(self, key, text, entry=None, account="甲", **kw):
        main = self.store.open(account)["main_id"]
        return self.engine.submit(account, key, entry or main, text, timezone="Asia/Shanghai", **kw)

    def parts(self, key, account="甲"):
        return self.store.request(account, key)["dispatches"]

    def done(self, key, account="甲"):
        # Deterministically advance the same durable jobs claimed by background threads.
        while self.engine.route_next():
            pass
        while True:
            job = self.engine.claim()
            if not job:
                break
            self.engine.execute(job)
        parts = self.parts(key, account)
        self.assertTrue(parts)
        self.assertTrue(all(d["status"] == "completed" for d in parts), parts)
        return parts

    def wait_for(self, predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(.015)
        self.fail("Timed out waiting for the observable product state")

    def test_A01_devices_open_one_main_and_cold_start(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(lambda _: Store(self.db_path).open("甲")["main_id"], range(2)))
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(Store(self.db_path).open("甲")["main_id"], ids[0])
        self.assertEqual([c["kind"] for c in self.store.open("甲")["conversations"]], ["main"])

    def test_A02_greeting_and_two_independent_deliverables(self):
        self.send("g", "你好")
        greeting, = self.done("g")
        self.assertEqual((greeting["action"], self.conversation(greeting["target_id"])["purpose"]), ("direct","other"))
        self.send("mixed", "准备预算评审，另外整理本周读书笔记")
        budget, reading = self.done("mixed")
        self.assertIn("预算", budget["text"])
        self.assertIn("读书", reading["text"])
        self.assertEqual(len({budget["target_id"], reading["target_id"], self.main}), 3)
        cards = [r["dispatch"] for r in self.store.timeline("甲", self.main)["items"]
                 if r["role"] == "dispatch" and r["request_id"] == "mixed"]
        self.assertEqual([c["result_id"] for c in cards], [budget["result_id"], reading["result_id"]])
        self.assertTrue(all(c["result_preview"] and c["result"]==c["result_preview"] for c in cards))

    def test_A03_implicit_budget_continuation_and_reading_reply(self):
        self.send("mixed", "准备预算评审，另外整理本周读书笔记")
        budget, reading = self.done("mixed")
        self.send("quote", "预算换成新版报价")
        self.send("follow", "展开第二点", reply_to=reading["result_id"])
        self.assertEqual(self.done("quote")[0]["target_id"], budget["target_id"])
        self.assertEqual(self.done("follow")[0]["target_id"], reading["target_id"])
        self.assertEqual(Counter(c[3] for c in self.worker.calls)["展开第二点"], 1)
        self.assertEqual(Counter(c[3] for c in self.worker.calls)["预算换成新版报价"], 1)

    def test_A04_ambiguous_material_waits_for_single_choice(self):
        a, b = self.child("预算"), self.child("培训")
        for key, cid in (("a", a), ("b", b)):
            self.send(key, "这是一版材料", entry=cid)
            self.done(key)
        n = len(self.worker.calls)
        self.send("ambiguous", "继续改那份材料")
        self.engine.route_next()
        choice, = self.parts("ambiguous")
        self.assertEqual(choice["status"], "clarify")
        self.assertEqual(set(choice["candidates"]), {a, b})
        self.assertIsNone(self.engine.claim())
        self.engine.choice("甲", "ambiguous", choice["id"], choice["version"], target_id=b)
        self.assertEqual(self.done("ambiguous")[0]["target_id"], b)
        self.assertEqual([c[1] for c in self.worker.calls[n:]], [b])

    def test_A05_manual_creation_rename_and_persistent_fixed_target(self):
        cid = self.child("我的窗口")
        self.child("预算评审")
        old = self.conversation(cid)
        self.store.patch("甲", cid, old["version"], title="阅读笔记")
        self.send("manual", "重新核对预算", entry=cid)
        self.assertEqual(self.done("manual")[0]["target_id"], cid)
        reopened = Store(self.db_path)
        self.assertEqual(next(c["title"] for c in reopened.open("甲")["conversations"] if c["id"] == cid), "阅读笔记")
        rows = reopened.timeline("甲", cid)["items"]
        self.assertTrue(any(r["role"] == "user" and r["text"] == "重新核对预算" for r in rows))
        self.assertTrue(any(r.get("dispatch", {}).get("result") for r in rows))
        self.assertFalse(reopened.timeline("甲", self.main)["items"])

    def test_A06_receipt_while_worker_busy_and_fifo_per_target(self):
        budget = self.child("预算")
        self.engine.start()
        self.send("slow", "慢任务", target_id=budget)
        self.assertTrue(self.worker.waiting.wait(3))
        admitted = self.send("another", "整理露营装备")
        self.assertEqual(admitted["id"], "another")
        self.wait_for(lambda: self.parts("another") and self.parts("another")[0]["status"] == "completed")
        self.assertEqual(self.parts("slow")[0]["status"], "running")
        for key in ("第二条", "第三条"):
            self.send(key, key, target_id=budget)
        self.worker.release.set()
        self.wait_for(lambda: self.parts("第三条")[0]["status"] == "completed")
        self.assertEqual([c[3] for c in self.worker.calls if c[1] == budget], ["慢任务", "第二条", "第三条"])
        for key in ("slow", "another", "第二条", "第三条"):
            d, = self.parts(key)
            self.assertEqual(self.store.source("甲", d["result_id"])["request_id"], key)

    def test_A07_queued_running_completed_redirect_and_late_result(self):
        a, b, c = [self.child(s) for s in ("预算", "阅读", "旅行")]
        queued = self.send("queued", "排队材料", target_id=a)["dispatches"][0]
        self.engine.redirect("甲", queued["id"], b, queued["version"])
        self.done("queued")
        self.assertEqual([r[1] for r in self.worker.calls if r[3] == "排队材料"], [b])
        self.send("slow", "慢任务", target_id=a)
        old = self.engine.claim()
        with ThreadPoolExecutor(1) as pool:
            late = pool.submit(self.engine.execute, old)
            try:
                self.assertTrue(self.worker.waiting.wait(3))
                d, = self.parts("slow")
                self.engine.redirect("甲", d["id"], c, d["version"])
                waiting, = self.parts("slow")
                self.assertEqual((waiting["status"], waiting["pending_target_id"]), ("confirm_redirect", c))
                self.assertIsNone(self.engine.claim())
                self.engine.redirect("甲", d["id"], c, waiting["version"], confirm=True)
                accepted, = self.done("slow")
            finally:
                self.worker.release.set()
            late.result(3)
        result, = self.parts("slow")
        self.assertEqual((result["target_id"], result["result_id"]), (c, accepted["result_id"]))
        self.assertTrue(any(r["kind"] == "superseded_result" for r in self.store.timeline("甲", a)["items"]))
        before = len(self.worker.calls)
        self.engine.redirect("甲", result["id"], b, result["version"])
        corrected, = self.done("slow")
        self.assertEqual((corrected["target_id"], corrected["result_id"]), (b, result["result_id"]))
        self.assertEqual(before, len(self.worker.calls))

    def test_A08_archived_match_offers_new_target_and_restore_keeps_history(self):
        reading = self.child("读书笔记")
        self.send("old", "我已读完第二章", entry=reading)
        original = self.done("old")[0]["result_id"]
        self.archive(reading)
        self.send("new", "整理读书笔记")
        self.engine.route_next()
        pending, = self.parts("new")
        self.assertEqual((pending["status"],pending["candidates"]),("clarify",[reading]))
        self.engine.choice("甲","new",pending["id"],pending["version"],title="新的读书笔记")
        different, = self.done("new")
        self.assertNotEqual(different["target_id"], reading)
        with self.assertRaises(Error):
            self.send("blocked", "继续", entry=reading)
        self.archive(reading, False)
        self.send("after", "继续第三章", entry=reading)
        self.assertEqual(self.done("after")[0]["target_id"], reading)
        self.assertEqual(self.store.source("甲", original)["conversation_id"], reading)

    def test_A09_fixed_week_cross_session_evidence_and_author(self):
        self.at("2026-12-03T01:00:00Z")
        reading = self.child("读书笔记")
        old = self.child("上周盘点")
        self.at("2026-12-06T15:59:59Z")  # Local Sunday 23:59:59
        self.send("past", "我已交付旧清单", entry=old)
        self.done("past")
        self.at("2026-12-06T16:00:00Z")  # Local Monday 00:00:00
        self.send("draft", "请准备预算评审草稿")
        draft, = self.done("draft")
        budget = draft["target_id"]
        self.at("2026-12-08T07:00:00Z")
        self.send("read", "我已读完第二章", entry=reading)
        self.done("read")
        self.at("2026-12-09T07:00:00Z")
        travel = self.child("旅行")
        self.send("travel", "讨论下月出行", entry=travel)
        self.done("travel")
        self.archive(travel)
        self.at("2026-12-10T07:00:00Z")
        self.send("sent", "预算表发给小林了", entry=budget)
        self.done("sent")
        other_budget = self.child(self.conversation(budget)["title"], "乙")
        self.send("other", "我已交付乙方私人清单", entry=other_budget, account="乙")
        self.done("other", "乙")
        self.at("2026-12-11T10:00:01Z")  # One second after the snapshot
        self.send("future", "我已交付快照后的清单", entry=old)
        self.done("future")
        self.at("2026-12-11T10:00:00Z")
        self.send("weekly", "这周我都做了什么？")
        result, = self.done("weekly")
        text = result["result"]
        for required in ("2026-12-07", "2026-12-11 18:00", "Asia/Shanghai"):
            self.assertIn(required, text)
        for excluded in ("旧清单", "私人清单", "快照后的清单"):
            self.assertNotIn(excluded, text)
        bins = {}
        heading = None
        for line in text.splitlines():
            if line in ("用户确认完成", "助理产出", "进行中", "讨论、计划与更正"):
                heading = line
            elif line.startswith("- "):
                number = int(line.rsplit("[来源 ", 1)[1].rstrip("]"))
                source = self.store.source("甲", result["sources"][number - 1])
                self.assertIn(source["text"], line)
                bins.setdefault(heading, []).append(source)
        for sentence, category, actor, cid in (
            ("预算表发给小林了", "用户确认完成", "user", budget),
            ("我已读完第二章", "用户确认完成", "user", reading),
            ("预算评审草稿第1版", "助理产出", "assistant", budget),
            ("讨论下月出行", "讨论、计划与更正", "user", travel),
        ):
            self.assertEqual(text.count(sentence), 1)
            originals = [s for s in bins[category] if s["text"] == sentence]
            self.assertEqual([(s["role"], s["conversation_id"]) for s in originals], [(actor, cid)])
        self.assertIn(draft["result_id"], result["sources"])
        self.assertEqual(len(result["sources"]), len(set(result["sources"])))

    def test_A10_empty_interval_read_failure_and_retry(self):
        self.send("empty", "上周我都做了什么？")
        empty, = self.done("empty")
        self.assertIn("没有找到已完成记录", empty["result"])
        self.assertIn("2026-11-30", empty["result"])
        self.assertFalse(empty["sources"])
        cid = self.child("材料核实")
        self.send("progress", "我已提交样品", entry=cid)
        self.done("progress")

        def history(account, current, cursor):
            if current == cid:
                raise OSError("fixture history unavailable")
            return {"rows": [], "cursor": cursor}

        self.worker.history = history
        self.send("missing", "这周我都做了什么？")
        self.engine.route_next()
        self.engine.execute(self.engine.claim())
        gap, = self.parts("missing")
        self.assertEqual(gap["status"], "failed")
        self.assertIn("未覆盖", gap["result"])
        self.assertIn("材料核实", gap["result"])
        self.assertNotIn("没有找到已完成记录", gap["result"])
        self.worker.history = lambda account, current, cursor: {"rows": [], "cursor": cursor}
        self.engine.retry("甲", gap["id"], gap["version"])
        complete, = self.done("missing")
        self.assertNotIn("未覆盖", complete["result"])
        self.assertIn("我已提交样品", complete["result"])

    def test_A11_replay_choice_contention_reconnect_restart_and_unknown(self):
        a, b = self.child("A 材料"), self.child("B 材料")
        self.send("once", "继续改那份材料")
        self.send("once", "继续改那份材料")
        self.engine.route_next()
        pick, = self.parts("once")

        def choose(cid):
            try:
                self.engine.choice("甲", "once", pick["id"], pick["version"], target_id=cid)
                return 200
            except Error as e:
                return e.status

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(choose, (a, b)), (200, 409))
        stored, = self.done("once")
        self.assertEqual(len(self.worker.calls), 1)
        first = self.store.events("甲", limit=2)
        tail = self.store.events("甲", after=first["cursor"])
        again = self.store.events("甲", after=first["cursor"])
        self.assertEqual(tail, again)
        merged = [event["id"] for event in first["events"] + tail["events"]]
        self.assertEqual(sorted(set(merged)), merged)
        self.assertTrue(self.store.events("甲", after=tail["cursor"] + 1000)["reset"])
        self.send("interrupted", "等待外部回执", target_id=b)
        self.assertIsNotNone(self.engine.claim())  # Crash after committing running, before final receipt.
        reopened = Store(self.db_path)
        recovery = Engine(reopened, self.worker, clock=lambda: self.clock)
        self.addCleanup(recovery.stop)
        recovery.start()
        self.wait_for(lambda: reopened.request("甲", "interrupted")["dispatches"][0]["status"] == "unknown")
        self.assertEqual(reopened.request("甲", "once")["dispatches"][0]["result_id"], stored["result_id"])
        self.assertEqual([c[3] for c in self.worker.calls], ["继续改那份材料"])
        rows = reopened.timeline("甲", self.main)["items"]
        self.assertEqual(sum(r["role"] == "dispatch" and r["request_id"] == "once" for r in rows), 1)

    def test_A12_foreign_targets_choices_and_sources_look_missing(self):
        self.child("预算")
        self.child("读书")
        theirs = self.child("预算", "乙")
        self.send("private", "乙的私人预算", account="乙", entry=theirs)
        source = self.done("private", "乙")[0]["result_id"]
        before = self.store.timeline("乙", theirs)
        self.send("amb", "继续吧")
        self.engine.route_next()
        choice, = self.parts("amb")
        self.assertEqual(choice["status"], "clarify")
        for operation in (
            lambda: self.send("bad", "归入预算", target_id=theirs),
            lambda: self.engine.choice("甲", "amb", choice["id"], choice["version"], target_id=theirs),
            lambda: self.store.source("甲", source),
        ):
            with self.assertRaises(Error) as failure:
                operation()
            self.assertEqual(failure.exception.status, 404)
            self.assertNotIn("预算", str(failure.exception))
        self.assertEqual(self.store.timeline("乙", theirs), before)
        self.assertIsNone(self.engine.claim())

    def test_A13_invalid_or_unavailable_router_preserves_input(self):
        target = self.child("日常讨论")

        def unavailable(*_):
            raise TimeoutError("fixture router is unavailable")

        def invalid(text, _):
            return {"parts": [{"action": "existing", "target": "missing", "text": text}]}

        for key, broken_model in (("offline", unavailable), ("invalid", invalid)):
            with self.subTest(key=key):
                self.engine.router = lambda t, c: route(t, c, model=broken_model)
                original = "核对材料的第二个标注"
                self.send(key, original)
                self.engine.route_next()
                reloaded = Store(self.db_path).request("甲", key)
                self.assertEqual(reloaded["text"], original)
                pick, = reloaded["dispatches"]
                self.assertEqual(pick["status"], "clarify")
                self.assertIsNone(self.engine.claim())
                args = {"target_id": target} if key == "offline" else {"title": "新材料"}
                self.engine.choice("甲", key, pick["id"], pick["version"], **args)
                completed, = self.done(key)
                if key == "offline":
                    self.assertEqual(completed["target_id"], target)
                else:
                    self.assertEqual(self.conversation(completed["target_id"])["title"], "新材料")
                self.assertEqual(self.worker.calls[-1][3], original)


if __name__ == "__main__":
    unittest.main()
