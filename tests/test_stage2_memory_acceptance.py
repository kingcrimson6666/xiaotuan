"""S01-S06 through the actual product ledger, including restart and imported rows."""
import unittest
from assistant_support import Fixture
from assistant import memory
from store import Error, Store


class Acceptance(unittest.TestCase):
    def setUp(self):
        self.f=Fixture()
        self.addCleanup(self.f.close)
        self.f.set_time("2026-11-02T10:00:00+08:00")

    def ask(self,q):
        with self.f.store.tx() as db:
            return memory.recall(db,"a",q,self.f.now.isoformat())

    def test_S01(self):
        f=self.f
        f.engine.router=lambda text,cs:[dict(action="new",title="主入口分派",text=text)]
        samples=["我住杭州","我曾参加南京峰会","我喜欢上午开会","我习惯先写提纲再写正文","明天我要提交季报","小林是我的同事"]
        mid=f.store.open("a")["main_id"]
        for j,text in enumerate(samples):
            if j%2:
                f.send("二级",text)
            else:
                answer=f.engine.submit("a",str(j),mid,text,timezone="Asia/Shanghai")
                self.assertEqual(len(answer["dispatches"]),1)
        f.drain()
        rows=f.state()["memories"]
        self.assertEqual({r["kind"] for r in rows},{"fact","experience","preference","procedure","future","relationship"})
        for row in rows:
            data=dict(id=row["id"],text=row["text"],role="user",created_at=row["at"])
            for _ in range(2):
                f.store.apply_history("a",row["cid"],[data],None)
            self.assertEqual(f.store.source("a",row["source_id"])["role"],"user")
        f.restart()
        f.drain()
        self.assertEqual(len(f.state()["memories"]),6)

    def test_S02(self):
        f=self.f
        f.set_time("2026-05-01T10:00:00+08:00")
        f.send("老项目","海棠项目代号 Pine，选用 SQLite 的原因是便于离线使用。")
        f.drain()
        cid=f.child("老项目")
        f.store.patch("a",cid,1,archived=True)
        f.set_time("2026-12-05T11:00:00+08:00")
        f.restart()
        row,=self.ask("当初 Pine 为什么选型？")
        other=Store(f.store.path)
        self.assertIn("离线",other.source("a",row["source_id"])["text"])
        with other.tx() as db:
            self.assertTrue(other.conv(db,"a",cid)["archived"])

    def test_S03(self):
        f=self.f
        for n in ("青山","秋水"):
            f.send(n,n+"项目给小林发了预算"+n)
        f.drain()
        rows=self.ask("上次给小林什么了")
        self.assertEqual(len(rows),2)
        self.assertTrue(all(x["ambiguous"] for x in rows))
        row,=self.ask("秋水项目给小林什么了")
        self.assertEqual(row["cid"],f.child("秋水"))
        self.assertFalse(self.ask("秋水项目客户付款了吗"))

    def test_S04(self):
        f=self.f
        f.set_time("2026-09-01T11:00:00+08:00")
        f.send("生活","我住杭州")
        f.set_time("2026-11-15T11:00:00+08:00")
        f.send("生活","十月搬到上海")
        f.drain()
        f.store.apply_history("a",f.child("旧记录"),[dict(id="early",text="我住杭州",
            role="user",created_at="2026-09-14T11:00:00+08:00")],None)
        f.drain()
        self.assertIn("杭州",self.ask("九月我住哪里")[0]["text"])
        self.assertIn("上海",self.ask("我现在住哪里")[0]["text"])

    def test_S05(self):
        f=self.f
        text="请记住我的预算上限为9356元"
        f.send("采购",text)
        f.drain()
        fact,=self.ask("预算上限是多少")
        f.cmd("correct",fact["id"],{"text":"预算上限5312元"})
        self.assertEqual(self.ask("预算上限是多少")[0]["text"],"预算上限5312元")
        f.cmd("forget",fact["id"])
        f.store.apply_history("a",f.child("旧记录"),[dict(id="copy",text=text,role="user",created_at=f.now.isoformat())],None)
        f.restart()
        f.drain()
        with f.store.tx(True) as db:
            memory.rebuild(db,"a")
        self.assertFalse(self.ask("预算上限是多少"))
        self.assertEqual(f.store.source("a",fact["source_id"])["text"],text)
        self.assertEqual(f.store.review("a","2027")[0],[])
        f.cmd("brief","",{"period":"year"})
        self.assertNotRegex(f.state()["briefs"][0]["text"],"5312|9356")

    def test_S06(self):
        f=self.f
        f.cmd("disable_source",f.child("关闭"))
        f.send("关闭","我住在长沙")
        f.send("普通","不记这段，我住在洛阳")
        f.send("普通","我的令牌是sk-abcdefghijklmno")
        f.send("普通","我喜欢松江周末散步")
        f.drain()
        fact,=f.state()["memories"]
        self.assertIn("松江",fact["text"])
        self.assertFalse(f.state("b")["memories"])
        with self.assertRaises(Error):
            f.store.source("b",fact["source_id"])
        with self.assertRaises(ValueError):
            f.cmd("forget",fact["id"],account="b")
        with f.store.tx() as db:
            self.assertFalse(memory.recall(db,"b","松江",f.now.isoformat()))
            self.assertFalse(db.execute("SELECT 1 FROM pa_mem_terms WHERE term LIKE '%abcdefgh%'").fetchone())
