import concurrent.futures
import tempfile
import unittest
from pathlib import Path
from engine import Engine
from store import Error, Store


class Runtime:
    def __init__(self):
        self.opened = []
        self.calls = []

    def open_child(self, store, account, cid):
        self.opened.append((account, cid))

    def run(self, account, cid, aid, text):
        self.calls.append((account, cid, aid, text))
        return "已完成：" + text


class InboxRouting(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "ledger.db")
        self.runtime = Runtime()
        self.engine = Engine(self.store, self.runtime, inline_routing=True)
        self.main = self.store.open("owner")["main_id"]

    def send(self, key, text, **kwargs):
        return self.engine.submit("owner", key, self.main, text, **kwargs)["dispatches"][0]

    def drain(self):
        while row := self.engine.claim():
            self.engine.execute(row)

    def test_A01_A05_A06_specials_are_unique_and_scoped(self):
        manual = self.store.create("owner", "其他")
        requests = [("hi","你好"), ("help","你能做什么"), ("hi","你好"),
                    ("recap","这周我都做了什么"), ("recap2","这周我都做了什么")]
        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            parts = list(pool.map(lambda pair:self.send(*pair), requests))
        other, review = parts[0]["target_id"], parts[3]["target_id"]
        self.assertEqual([d["target_id"] for d in parts], [other,other,other,review,review])
        self.assertEqual(len({other,review,self.main,manual["id"]}), 4)
        self.drain()
        self.assertEqual(len(self.runtime.calls), 2)
        self.assertIn(("owner", review), self.runtime.opened)
        with self.store.tx() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM attempts").fetchone()[0],4)
            self.assertFalse(db.execute("SELECT 1 FROM records WHERE conversation_id=? AND role='assistant'",(self.main,)).fetchone())
            for key, _ in requests:
                part = self.store.req(db,"owner",key)["dispatches"][0]
                self.assertEqual(self.store.source_in(db,"owner",part["result_id"])["conversation_id"],part["target_id"])
                for source in part["sources"]:
                    self.assertNotEqual(self.store.source_in(db,"owner",source)["conversation_id"],review)
        second = self.engine.submit("second","hi",self.store.open("second")["main_id"],"你好")
        self.assertNotEqual(second["dispatches"][0]["target_id"],other)

    def seed_trip(self,title,date):
        cid = self.store.register_existing("owner",title,title)["id"]
        self.store.apply_history("owner",cid,[dict(id="1",role="user",text="杭州出差的预算已提交",created_at=date+"T03:00:00Z")],"eof")
        return cid

    def test_A14_A15_old_evidence_and_archive_confirmation(self):
        cid = self.seed_trip("十月台账","2026-10-01")
        self.assertEqual(self.send("old","上次杭州出差的预算，加一晚住宿")["target_id"],cid)
        self.assertNotEqual(self.send("independent","给下个月另一次杭州出差做新预算")["target_id"],cid)
        self.drain()
        with self.store.tx() as db:
            version = self.store.conv(db,"owner",cid)["version"]
        self.store.patch("owner",cid,version,archived=True)
        pending = self.send("archived","继续十月台账")
        self.assertEqual((pending["status"],pending["candidates"]),("clarify",[cid]))
        with self.assertRaises(Error):
            self.engine.choice("owner","archived",pending["id"],pending["version"],target_id=cid)
        part = self.engine.choice("owner","archived",pending["id"],pending["version"],target_id=cid,restore=True)["dispatches"][0]
        self.assertEqual((part["status"],part["target_id"]),("queued",cid))

    def test_A14_two_old_trips_require_choice(self):
        options = {self.seed_trip("秋季一组","2026-10-01"),self.seed_trip("秋季二组","2026-10-17")}
        part = self.send("choose","上次杭州出差的预算，加一晚住宿")
        self.assertEqual(part["status"],"clarify")
        self.assertEqual(set(part["candidates"]),options)

    def test_accepted_turn_finishes_while_archived_and_transcript_is_one_result(self):
        from datetime import datetime, timezone
        target=self.store.create("owner","会场")["id"]
        part=self.send("draft","草拟材料",target_id=target)
        job=self.engine.claim()
        row=dict(id="42",role="assistant",text="已完成：草拟材料",
                 created_at=datetime.now(timezone.utc).isoformat(),submission_id=job["id"])
        self.store.apply_history("owner",target,[row],"end")
        self.store.patch("owner",target,1,archived=True)
        self.engine.execute(job)
        self.store.apply_history("owner",target,[row],"end")
        self.store.apply_history("owner",target,[row],"end",reset=True)
        workspace=self.store.open("owner")
        self.assertNotIn(target,workspace["recent_ids"])
        target_row=next(c for c in workspace["conversations"] if c["id"]==target)
        self.assertTrue(target_row["archived"] and target_row["unread"])
        items=self.store.timeline("owner",target)["items"]
        result,=(r for r in items if r.get("result_seq"))
        self.assertEqual((result["dispatch"]["id"],result["native_row_id"]),(part["id"],"42"))
        self.assertEqual(result["dispatch"]["result_id"],target_row["result_record_id"])

    def test_recent_fifteen_plus_pinned_pending_and_failed(self):
        from datetime import datetime, timedelta, timezone
        ids=[self.store.create("owner","事项 "+str(i))["id"] for i in range(100)]
        self.store.set_pins("owner",[ids[0],ids[1]])
        at = datetime.now(timezone.utc) + timedelta(seconds=1)
        for index, cid in enumerate([ids[0], ids[4], *ids[-15:]]):
            row = dict(id="answer", role="assistant", text="会议纪要",
                       created_at=(at + timedelta(seconds=index)).isoformat())
            self.store.apply_history("owner", cid, [row], "end")
            if index >= 2:
                result = self.store.timeline("owner",cid)["items"][-1]
                self.store.mark_read("owner",cid,result["result_seq"])
        self.send("working","独立准备",target_id=ids[1])
        running=self.engine.claim()
        self.send("queued","待处理",target_id=ids[2])
        self.send("failure","待重试",target_id=ids[3])
        queued=self.engine.claim()
        failed=self.engine.claim()
        self.engine.finish(failed,"failed",error="暂不可用")
        self.assertEqual((running["target_id"],queued["target_id"],failed["target_id"]),tuple(ids[1:4]))
        ws=self.store.open("owner")
        self.assertEqual(ws["recent_ids"][:3],[self.main,*ids[:2]])
        self.assertEqual(set(ws["recent_ids"]),{self.main,*ids[:5],*ids[-15:]})
        self.assertEqual(len(ws["recent_ids"]),21)
        pages = [self.store.search_conversations("owner","",offset,25) for offset in range(0,100,25)]
        self.assertEqual([len(page["conversations"]) for page in pages], [25]*4)
        self.assertEqual({c["id"] for page in pages for c in page["conversations"]}, set(ids))
