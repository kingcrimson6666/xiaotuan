import concurrent.futures
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

import store
from engine import Engine


class Runtime:
    def __init__(self):
        self.calls = []
        self.started = threading.Event()
        self.release = threading.Event()

    def run(self, account, target, submission, text):
        self.calls.append((account, target, submission, text))
        if text == "等待" and len([c for c in self.calls if c[3] == text]) == 1:
            self.started.set()
            self.release.wait(5)
        return "结果：" + text


class LedgerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = store.Store(Path(temp.name) / "test.sqlite")
        self.main = self.db.open("甲")["main_id"]
        self.runtime = Runtime()
        self.engine = Engine(self.db, self.runtime, workers=2,inline_routing=True,
                             router=lambda t, cs: [{"action":"new", "title":t, "text":t}])
        self.addCleanup(self.engine.stop)
        self.addCleanup(self.runtime.release.set)

    def submit(self, rid, text, entry=None, **kw):
        return self.engine.submit("甲", rid, entry or self.main, text, **kw)["dispatches"][0]

    def get(self, rid):
        return self.db.request("甲", rid)["dispatches"][0]

    def done(self, rid):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            d = self.get(rid)
            if d["status"] == "completed":
                return d
            time.sleep(.015)
        self.fail(str(self.get(rid)))

    def test_main_previews_batch_queries_without_exposing_or_reading_child(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        reply = "\n".join(("## 标题", "正文含有 C# 与 #标签", "### 内容", "详情" * 100))
        self.runtime.run = lambda *args: reply
        self.engine.start()
        for n in range(6):
            self.submit("preview-" + str(n), f"任务 {n}")
        results = [self.done("preview-" + str(n)) for n in range(6)]
        original = self.db.tx
        queries = []

        @contextmanager
        def traced():
            with original() as db:
                db.set_trace_callback(queries.append)
                yield db

        with patch.object(self.db, "tx", traced):
            page = self.db.timeline("甲", self.main)
        self.assertLessEqual(len([q for q in queries if q.lstrip().upper().startswith("SELECT")]), 5)
        visible = [i for i in page["items"] if "dispatch" in i]
        self.assertEqual(len(visible), 6)
        for item in visible:
            view = item["dispatch"]
            self.assertTrue(view["result"].startswith("标题 正文含有 C# 与 #标签 内容 "))
            self.assertEqual(len(view["result"]), 180)
            self.assertEqual(view["result"], view["result_preview"])
            self.assertNotIn("result_conversation", view)
            self.assertNotIn("result_seq", item)
        child = results[0]["target_id"]
        self.assertTrue(self.db.source("甲", results[0]["result_id"])["text"].startswith("## 标题"))
        rows = self.db.timeline("甲", child)["items"]
        answers = [(row.get("dispatch") or {}).get("result") or row["text"] for row in rows]
        self.assertIn(reply, answers)
        self.assertTrue(next(c["unread"] for c in self.db.open("甲")["conversations"] if c["id"] == child))

    def test_single_main_and_idempotent_racing_submission(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(len(set(pool.map(lambda _: self.db.open("乙")["main_id"], range(12)))), 1)
            ids = list(pool.map(lambda _: self.submit("预算", "预算")["id"], range(12)))
        self.assertEqual(len(set(ids)), 1)
        with self.assertRaises(store.Error) as caught:
            self.submit("预算", "其他")
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(len(self.db.open("甲")["conversations"]), 2)

    def test_inline_retry_finishes_an_already_admitted_request(self):
        self.engine.inline_routing = False
        pending = self.engine.submit("甲", "pending", self.main, "预算")
        self.assertEqual(pending["dispatches"], [])
        self.engine.inline_routing = True
        routed = self.submit("pending", "预算")
        self.assertEqual(self.submit("pending", "预算")["id"], routed["id"])
        self.assertEqual(len(self.db.open("甲")["conversations"]), 2)

    def test_manual_archive_and_permission_boundaries(self):
        child = self.db.create("甲","材料")
        foreign = self.db.create("乙","材料") if self.db.open("乙") else None
        with self.assertRaises(store.Error) as caught:
            self.submit("非法","内容",target_id=foreign["id"])
        self.assertEqual(caught.exception.status,404)
        self.submit("手动","预算表发给小林了",child["id"])
        self.db.patch("甲",child["id"],child["version"],title="已提交",archived=True)
        with self.assertRaises(store.Error):
            self.submit("归档","继续",child["id"])
        self.engine.start()
        answer = self.done("手动")
        self.assertEqual(answer["target_id"],child["id"])
        self.assertEqual(self.db.timeline("甲",self.main)["items"],[])
        self.assertEqual(self.db.source("甲",answer["result_id"])["conversation_id"],child["id"])
        with self.assertRaises(store.Error) as caught:
            self.db.source("乙",answer["result_id"])
        self.assertEqual(caught.exception.status,404)

    def test_ambiguous_invalid_route_and_choice_race(self):
        a,b = [self.db.create("甲","预算")["id"] for _ in range(2)]
        self.engine.router = lambda t, cs: [{"action":"existing","text":t,"target":"invalid"}]
        d = self.submit("r","继续")
        self.assertEqual(d["status"],"clarify")
        self.assertEqual(set(d["candidates"]),{a,b})
        def choose(target):
            try:
                self.engine.choice("甲","r",d["id"],d["version"],target_id=target)
                return 200
            except store.Error as e:
                return e.status
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(choose,[a,b]),[200,409])
        self.engine.start()
        self.done("r")
        self.assertEqual(len(self.runtime.calls),1)

    def test_queue_order_parallelism_redirect_and_stale_completion(self):
        a,b,c = [self.db.create("甲",t)["id"] for t in "ABC"]
        d = self.submit("slow","等待",target_id=a)
        queued = self.submit("move","移动",target_id=a)
        self.engine.redirect("甲",queued["id"],b,queued["version"])
        self.engine.start()
        self.assertTrue(self.runtime.started.wait(3))
        self.assertEqual(self.done("move")["target_id"],b)
        self.submit("second","第二",target_id=a)
        self.submit("third","第三",target_id=a)
        d = self.get("slow")
        wait = self.engine.redirect("甲",d["id"],c,d["version"])["dispatches"][0]
        self.assertEqual(wait["status"],"confirm_redirect")
        self.engine.redirect("甲",d["id"],c,wait["version"],confirm=True)
        new_result = self.done("slow")["result_id"]
        self.assertEqual(self.db.source("甲",new_result)["conversation_id"],c)
        self.runtime.release.set()
        self.done("third")
        self.assertEqual(self.get("slow")["result_id"],new_result)
        self.assertEqual([r[3] for r in self.runtime.calls if r[1]==a],["等待","第二","第三"])
        final = self.get("third")
        self.engine.redirect("甲",final["id"],b,final["version"])
        self.assertEqual(self.get("third")["result_id"],final["result_id"])
        self.assertEqual(len(self.runtime.calls),5)
        self.assertTrue(any(i["text"]=="结果：等待" for i in self.db.timeline("甲",a)["items"]))

    def test_restart_repairs_existing_result_or_marks_unknown(self):
        a,b = [self.db.create("甲",t)["id"] for t in "AB"]
        self.submit("found","已执行",target_id=a)
        self.submit("unknown","待核对",target_id=b)
        self.assertTrue(self.engine.claim())
        self.assertTrue(self.engine.claim())
        self.runtime.recover = lambda acct, target, sub, text: "历史结果" if target==a else None
        self.engine.start()
        self.assertEqual(self.done("found")["result"],"历史结果")
        deadline=time.monotonic()+3
        while self.get("unknown")["status"]=="running" and time.monotonic()<deadline:
            time.sleep(.02)
        self.assertEqual(self.get("unknown")["status"],"unknown")
        self.assertEqual(self.runtime.calls,[])
        events=self.db.events("甲")
        self.assertEqual(self.db.events("甲",events["cursor"])["events"],[])
        self.assertEqual(len({e["id"] for e in events["events"]}),len(events["events"]))

    def test_durable_admission_returns_before_routing_and_serializes_topics(self):
        opened, release = threading.Event(),threading.Event()
        def slow(text,options):
            opened.set()
            release.wait(3)
            if options:
                return [{"action":"existing","target":options[0]["id"],"text":text}]
            return [{"action":"new","title":"同一主题","text":text}]
        service=Engine(self.db,self.runtime,router=slow)
        self.addCleanup(service.stop)
        self.addCleanup(release.set)
        first=service.submit("甲","one",self.main,"第一个")
        self.assertEqual(first["status"],"accepted")
        self.assertFalse(opened.is_set())
        service.start()
        self.assertTrue(opened.wait(1))
        second=service.submit("甲","two",self.main,"继续")
        self.assertEqual(second["dispatches"],[])
        release.set()
        deadline=time.monotonic()+4
        while not self.db.request("甲","two")["dispatches"] and time.monotonic()<deadline:
            time.sleep(.01)
        self.assertEqual(self.done("one")["target_id"],self.done("two")["target_id"])

    def test_review_sources_imported_history_gaps_and_cursor_replay(self):
        self.engine.clock=lambda: datetime(2026,12,11,10,tzinfo=timezone.utc)
        legacy=self.db.register_existing("甲","legacy-1","归档旅行")
        self.db.patch("甲",legacy["id"],legacy["version"],archived=True)
        budget=self.db.create("甲","预算")
        self.submit("manual","预算表发给小林了",budget["id"])
        self.runtime.run=lambda *_:"我已生成预算草稿"
        self.engine.start()
        result=self.done("manual")
        seen=[]
        def history(account,cid,cursor=None):
            seen.append((cid,cursor))
            if cursor is not None:
                return {"rows":[],"cursor":cursor}
            if cid==budget["id"]:
                return {"rows":[dict(id="raw-user",role="user",text="预算表发给小林了",created_at="2026-12-11T10:00:00Z",submission_id=result["submission_id"]),
                                dict(id="raw-result",role="assistant",text="我已生成预算草稿",created_at="2026-12-11T10:00:00Z",submission_id=result["submission_id"])],"cursor":"end"}
            return {"rows":[dict(id="remote",role="user",text="下月计划旅行",created_at="2026-12-09T09:00:00Z")],"cursor":"end"}
        self.runtime.history=history
        self.engine.router=lambda t,cs:[{"action":"summary","text":t}]
        self.submit("review","这周我都做了什么",timezone="Asia/Shanghai")
        review=self.done("review")
        for token in ["2026-12-07","下月计划旅行","预算表发给小林了","我已生成预算草稿"]:
            self.assertEqual(review["result"].count(token),1)
        sources=[self.db.source("甲",sid) for sid in review["sources"]]
        self.assertIn(legacy["id"],[s["conversation_id"] for s in sources])
        self.assertIn(result["result_id"],review["sources"])
        def broken(account,cid,cursor=None):
            if cid==legacy["id"]:
                raise OSError("unavailable")
            return history(account,cid,cursor)
        self.runtime.history=broken
        self.submit("broken","这周我都做了什么",timezone="Asia/Shanghai")
        until=time.monotonic()+4
        while self.get("broken")["status"]!="failed" and time.monotonic()<until:
            time.sleep(.01)
        partial=self.get("broken")
        self.assertIn("未覆盖",partial["result"])
        self.runtime.history=history
        self.engine.retry("甲",partial["id"],partial["version"])
        self.assertNotIn("未覆盖",self.done("broken")["result"])
        self.assertIn((legacy["id"],"end"),seen)

    def test_choice_idempotency_key(self):
        self.engine.router=lambda t,cs:[{"action":"clarify","text":t}]
        pick=self.submit("ask","继续")
        kwargs=dict(title="项目",idempotency_key="按钮重试")
        first=self.engine.choice("甲","ask",pick["id"],pick["version"],**kwargs)
        replay=self.engine.choice("甲","ask",pick["id"],pick["version"],**kwargs)
        self.assertEqual(first["dispatches"][0]["target_id"],replay["dispatches"][0]["target_id"])

    def test_running_status_is_citable_and_no_longer_current_when_finished(self):
        child=self.db.create("甲","评审")["id"]
        self.submit("busy","等待",child)
        self.engine.start()
        self.assertTrue(self.runtime.started.wait(2))
        self.engine.router=lambda t,cs:[{"action":"summary","text":t}]
        self.submit("report","这周我都做了什么")
        report=self.done("report")
        self.assertTrue(any(self.db.source("甲",sid)["role"]=="system" for sid in report["sources"]))
        self.runtime.release.set()
        self.done("busy")
        self.submit("report2","这周我都做了什么")
        self.assertFalse(any(self.db.source("甲",sid)["role"]=="system" for sid in self.done("report2")["sources"]))

    def test_raw_id_reused_after_history_reset_expires_old_link(self):
        child=self.db.register_existing("甲","imported","预算")["id"]
        attrs=dict(id="original-position",role="user",created_at="2026-12-11T10:00:00Z")
        self.db.apply_history("甲",child,[dict(attrs,text="提交了初稿")],"first")
        one=self.db.timeline("甲",child)["items"][0]
        self.db.apply_history("甲",child,[dict(attrs,text="另一条记录")],"second",reset=True)
        self.assertEqual([row["text"] for row in self.db.timeline("甲",child)["items"]],["另一条记录"])
        with self.assertRaises(store.Error):
            self.db.source("甲",one["id"])

    def test_greeting_split_followup_and_reply_to_result_card(self):
        from intelligence import route
        self.engine.router=route
        self.engine.start()
        self.submit("hi","你好")
        with self.db.tx() as db:
            self.assertEqual(self.db.conv(db,"甲",self.done("hi")["target_id"])["purpose"],"other")
        parts=self.engine.submit("甲","split",self.main,"准备预算评审，另外整理本周读书笔记")["dispatches"]
        self.assertEqual(len(parts),2)
        deadline=time.monotonic()+4
        while time.monotonic()<deadline:
            parts=self.db.request("甲","split")["dispatches"]
            if all(d["status"]=="completed" for d in parts):
                break
            time.sleep(.01)
        self.assertTrue(all(d["result"] for d in parts))
        budget,book=parts
        self.assertNotEqual(budget["target_id"],book["target_id"])
        self.assertEqual(self.submit("price","预算换成新版报价")["target_id"],budget["target_id"])
        self.assertEqual(self.submit("second","展开第二点",reply_to=book["result_id"])["target_id"],book["target_id"])
        displayed=[i["dispatch"]["result_preview"] for i in self.db.timeline("甲",self.main)["items"]
                   if i.get("dispatch") and i["request_id"]=="split"]
        self.assertEqual(displayed,[budget["result"],book["result"]])

    def test_fixed_week_all_authorized_conversations_and_before_week_exclusion(self):
        from intelligence import route
        self.engine.router=route
        self.engine.clock=lambda:datetime(2026,12,11,10,tzinfo=timezone.utc)
        for account,logical,title,rows in [
            ("甲","budget","预算",[("2026-12-07","assistant","我已生成预算评审草稿"),("2026-12-10","user","预算表发给小林了")]),
            ("甲","reading","读书",[("2026-12-03","user","准备读书"),("2026-12-08","user","我读完第二章了")]),
            ("甲","travel","旅行",[("2026-12-09","user","讨论下月出行")]),
            ("甲","last","上周",[("2026-12-03","user","我已经完成上周论文")]),
            ("乙","budget","预算",[("2026-12-09","user","乙的保密事项完成了")]),
        ]:
            c=self.db.register_existing(account,logical,title)
            if logical=="travel":
                self.db.patch(account,logical,c["version"],archived=True)
            self.db.apply_history(account,logical,[dict(id=str(i),role=r,text=t,created_at=day+"T08:00:00Z")
                                  for i,(day,r,t) in enumerate(rows)],"eof")
        self.engine.start()
        self.submit("weekly","这周我都做了什么",timezone="Asia/Shanghai")
        report=self.done("weekly")
        for token in ["2026-12-07","2026-12-11","Asia/Shanghai","我已生成预算评审草稿","预算表发给小林了","我读完第二章了","讨论下月出行"]:
            self.assertEqual(report["result"].count(token),1)
        for token in ["上周论文","乙的保密事项"]:
            self.assertNotIn(token,report["result"])
        self.assertEqual(len(report["sources"]),4)
        for sid in report["sources"]:
            self.assertIn(self.db.source("甲",sid)["text"],report["result"])
            with self.assertRaises(store.Error):
                self.db.source("乙",sid)

    def test_unknown_retry_retains_place_ahead_of_later_messages(self):
        a=self.db.create("甲","连续对话")["id"]
        self.submit("first","第一条",a)
        old=self.engine.claim()
        self.engine.finish(old,"unknown",error="回执丢失")
        self.submit("next","第二条",a)
        self.assertIsNone(self.engine.claim())
        d=self.get("first")
        self.engine.retry("甲",d["id"],d["version"])
        self.engine.start()
        self.done("next")
        self.assertEqual([call[3] for call in self.runtime.calls],["第一条","第二条"])

    def test_unrouted_earlier_main_input_precedes_manual_input_to_same_target(self):
        budget=self.db.create("甲","预算")["id"]
        service=Engine(self.db,self.runtime,router=lambda t,cs:[{"action":"existing","target":budget,"text":t}])
        service.submit("甲","first",self.main,"请核对预算")
        service.submit("甲","second",budget,"按新版报价继续")
        self.assertIsNone(service.claim())
        self.assertTrue(service.route_next())
        job=service.claim()
        self.assertEqual(job["request_id"],"first")
        service.execute(job)
        self.assertEqual(service.claim()["request_id"],"second")

    def test_recovered_terminal_failure_releases_later_accepted_message(self):
        from hermes_backend import TurnFailed
        a=self.db.create("甲","材料")["id"]
        self.submit("first","前序",a)
        self.submit("second","后续",a)
        old=self.engine.claim()
        def known(*args):
            raise TurnFailed("先前提交已被执行器确认失败")
        self.runtime.recover=known
        self.engine.execute(old,recover=True)
        self.assertEqual(self.get("first")["status"],"failed")
        self.assertEqual(self.engine.claim()["request_id"],"second")

    def test_malformed_title_does_not_block_later_accepted_request(self):
        service=Engine(self.db,self.runtime,router=lambda t,cs:[{"action":"new","text":t,"title":"  " if t=="坏" else "正常"}])
        service.submit("甲","bad",self.main,"坏")
        service.submit("甲","good",self.main,"好")
        self.assertTrue(service.route_next())
        self.assertEqual(self.get("bad")["status"],"clarify")
        self.assertTrue(service.route_next())
        self.assertEqual(self.get("good")["status"],"queued")

    def test_large_history_coverage_resumes_and_reset_does_not_restore_obsolete_evidence(self):
        cid=self.db.register_existing("甲","remote","大历史")["id"]
        original=dict(id="obsolete",role="user",text="旧原文",created_at="2026-12-01T00:00:00Z")
        self.db.apply_history("甲",cid,[original],"old")
        sid=self.db.timeline("甲",cid)["items"][0]["id"]
        seen=[]
        def pages(account,conversation,cursor=None):
            seen.append(cursor)
            n=0 if cursor=="old" else int(cursor)
            return {"rows":[dict(original,id=str(n),text=str(n))],"reset":cursor=="old","cursor":str(n+1),"has_more":n<4}
        self.runtime.history=pages
        self.engine.history_pages=2
        self.assertTrue(self.engine.sync_history("甲"))
        self.assertEqual(self.db.histories("甲")[0][2],"2")
        evidence,_=self.db.review("甲","2026-12-11")
        self.assertNotIn("旧原文",[r["text"] for r in evidence])
        self.assertTrue(self.engine.sync_history("甲"))
        self.assertEqual(self.engine.sync_history("甲"),[])
        self.assertEqual(seen,["old","1","2","3","4"])
        with self.assertRaises(store.Error):
            self.db.source("甲",sid)

    def test_comparison_limits_reads_sources_and_failures_to_named_projects(self):
        from intelligence import route
        self.engine.router=route
        self.engine.clock=lambda:datetime(2026,12,11,10,tzinfo=timezone.utc)
        for cid,title in [("budget","预算评审"),("book","读书笔记"),("trip","旅行计划")]:
            self.db.register_existing("甲",cid,title)
        read=[]
        def history(account,cid,cursor=None):
            read.append(cid)
            if cid=="trip":
                raise OSError("无关会话暂不可读")
            item=dict(id="one",role="user",text=cid+" 已完成",created_at="2026-12-10T02:00:00Z")
            return {"rows":[item],"cursor":"end","has_more":False}
        self.runtime.history=history
        self.engine.start()
        self.submit("compare","比较预算评审和读书笔记这两个项目的进展")
        result=self.done("compare")
        self.assertCountEqual(read,["budget","book"])
        self.assertEqual({self.db.source("甲",s)["conversation_id"] for s in result["sources"]},{"budget","book"})

    def test_slow_remote_page_then_empty_sentinel_completes_same_read(self):
        from unittest.mock import patch
        self.db.register_existing("甲","slow","远程会话")
        def history(account,cid,cursor=None):
            if cursor:
                return {"rows":[],"cursor":cursor}
            return {"rows":[dict(id="r",role="user",text="已完成",created_at="2026-12-10T00:00:00Z")],"cursor":"end"}
        self.runtime.history=history
        with patch("engine.time.monotonic",side_effect=[0,5,10,15,20,25,30]):
            self.assertEqual(self.engine.sync_history("甲"),[])

    def test_empty_filtered_middle_page_with_more_advances_to_next_user_message(self):
        self.db.register_existing("甲","remote","工具会话")
        seen=[]
        def history(account,cid,cursor=None):
            seen.append(cursor)
            if cursor is None:
                return {"rows":[],"cursor":"after-tools","has_more":True}
            return {"rows":[dict(id="user",role="user",text="确认已交付",created_at="2026-12-11T02:00:00Z")],
                    "cursor":"end","has_more":False}
        self.runtime.history=history
        self.assertEqual(self.engine.sync_history("甲"),[])
        self.assertEqual(seen,[None,"after-tools"])
        self.assertEqual([r["text"] for r in self.db.review("甲","2026-12-12")[0]],["确认已交付"])


if __name__=="__main__":
    unittest.main()
