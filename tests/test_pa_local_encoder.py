"""No network, native dependency or trained model is needed to test the index lifecycle."""
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from assistant import local_encoder as encoder, memory
from security.memory_relay import recall_for_turn

NOW = "2026-12-09T09:00:00+08:00"
CLOCK = memory.stamp(NOW).timestamp()


class Matrix(dict):
    def fill(self, _):
        self.clear()

    def __missing__(self, key):
        return SimpleNamespace(fill=lambda _: self.pop(key, None))


class Probe:
    """A deterministic one-coordinate projection for the authorization tests."""
    np = SimpleNamespace(zeros=lambda *a, **kwargs: Matrix(),
                         einsum=lambda _, matrix, x: {i: matrix.get(i, 0) * x for i in range(1536)})

    def __init__(self):
        self.seen = []

    def __call__(self, text):
        self.seen.append(text)
        return 1


class LocalIndexTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.path = self.dir / "fixture.sqlite"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        memory.initialize(self.db)
        self.model = Probe()
        self.idx = encoder.LocalIndex("a", self.model)
        self.addCleanup(self.idx.close)

    def add(self, text, *, account="a", role="user", source="s"):
        return memory.ingest(self.db, account, "c", source, role, text, NOW)

    def search(self):
        return self.idx.search("a", memory.epoch(self.db, "a"), "之前那一件事情？")

    def test_new_commit_warms_without_first_sending_an_empty_search(self):
        self.db.execute("PRAGMA journal_mode=WAL")
        before = "2020-01-01T10:00:00+08:00"
        memory.ingest(self.db, "a", "c", "first", "user", "画夹放在书柜。", before)
        self.db.commit()
        self.idx.start(self.path)

        def wait_for(count):
            until = time.monotonic() + 5
            while len(self.model.seen) < count and time.monotonic() < until:
                time.sleep(.02)
            self.assertEqual(len(self.model.seen), count)

        wait_for(1)
        # Do not call search() or otherwise signal the worker.
        memory.ingest(self.db, "a", "c", "new", "user", "望远镜在壁炉旁边。", before)
        self.db.commit()
        wait_for(2)
        self.assertEqual(self.model.seen, ["画夹放在书柜。", "望远镜在壁炉旁边。"])

    def test_omit_clues_sensitive_material_replies_and_other_accounts(self):
        mid = self.add("小清把画夹收在白色书柜里。")
        self.add("另一个人的画板放在角落。", account="b")
        self.add("记住我的工资数额是示例数据。", source="private")
        self.add("不要记住我在白色书柜里放工具。", source="optout")
        self.add("我也许会带画夹去上课。", source="weak")
        self.add("助手输出了一句说明。", role="assistant", source="generated")
        self.idx.refresh(self.db, CLOCK)
        self.assertEqual(self.model.seen, ["小清把画夹收在白色书柜里。"])
        self.assertEqual(self.idx.search("b", 0, "其他人的查询"), {})
        self.assertEqual(self.search(), {(mid, 1): 1.0})
        self.idx.close()
        self.assertEqual(self.search(), {})
        self.assertFalse(self.idx._matrix)

    def test_new_revision_and_erasure_retire_vectors_before_refresh(self):
        mid = self.add("窗边有一张行程表。")
        self.idx.refresh(self.db, CLOCK)
        stale = self.search()
        self.assertEqual(stale, {(mid, 1): 1.0})
        stale_ranker = SimpleNamespace(search=lambda *_: stale)
        memory.command(self.db, "a", "correct", mid, {"text": "公园门口放着几块指路牌。"}, NOW)
        self.assertFalse(self.search())
        self.assertFalse(memory.recall(self.db, "a", "从前谁参加排练？", NOW, ranker=stale_ranker))
        self.idx.refresh(self.db, CLOCK)
        self.assertEqual(self.search(), {(mid, 2): 1.0})
        memory.command(self.db, "a", "forget", mid, {}, NOW)
        self.assertFalse(self.search())
        self.idx.refresh(self.db, CLOCK)
        self.assertFalse(self.search())
        self.assertFalse(memory.recall(self.db, "a", "窗边的行程表？", NOW, ranker=stale_ranker))

    def test_busy_encoder_does_not_queue_recall(self):
        self.add("窗边有一张行程表。")
        self.idx.refresh(self.db, CLOCK)
        with self.idx._cpu:
            self.assertFalse(self.search())
            self.assertTrue(memory.recall(self.db, "a", "窗边放着什么？", NOW, ranker=self.idx))

    def test_warmup_never_installs_a_synthetic_fact(self):
        self.idx.prime()
        self.assertEqual(len(self.model.seen), 1)
        self.assertFalse(self.idx._rows)
        self.assertFalse(self.db.execute("SELECT 1 FROM pa_mem_sources").fetchone())
        self.assertFalse(self.search())

    def test_normal_search_does_not_trigger_another_scan_of_the_ledger(self):
        self.add("资料放在书柜。")
        self.idx.refresh(self.db, CLOCK)
        self.assertTrue(self.search())
        self.assertFalse(self.idx._pending.is_set())

    def test_multi_event_queries_accept_several_close_semantic_neighbors(self):
        first = self.add("上个月我在西城参加了慢跑训练。")
        second = memory.ingest(self.db, "a", "next", "other", "user", "前天我去公园骑车了。", NOW)
        wrong = self.add("新书架靠墙放。", source="nothing")
        ranker = SimpleNamespace(search=lambda *_: {(first, 1): .67, (second, 1): .66, (wrong, 1): .39})
        query = "我最近有哪些户外锻炼？"
        hits = memory.recall(self.db, "a", query, NOW, ranker=ranker)
        self.assertEqual(set(row["id"] for row in hits), {first, second})
        self.assertTrue(all(row.get("semantic_only") for row in hits))
        self.assertFalse(memory.recall(self.db, "a", "我在成都有哪些户外锻炼？", NOW, ranker=ranker))
        self.assertFalse(memory.recall(self.db, "a", "我户外锻炼的花费是多少元？", NOW, ranker=ranker))
        memory.command(self.db, "a", "forget", first, {}, NOW)
        self.assertEqual([r["id"] for r in memory.recall(self.db, "a", query, NOW, ranker=ranker)], [second])

    def test_close_personal_paraphrase_beats_third_party_and_format_instructions(self):
        first = self.add("我平常在梨花路练习滑冰。仅回复收到，不使用工具。")
        second = self.add("城区少年队每周三在河边训练。", source="team")
        self.add("我上周去徒步，地点是北山。", source="hike")
        query = "我一般上哪儿滑行训练？"
        observed = []

        def search(account, revision, text):
            observed.append(text)
            return {(first, 1): .61, (second, 1): .62}

        for suffix in ("", "只答地点，不使用工具，没有记录就说不知道。"):
            result = memory.recall(self.db, "a", query + suffix, NOW, ranker=SimpleNamespace(search=search))
            self.assertEqual(result[0]["id"], first)
            self.assertEqual(result[0]["text"], "我平常在梨花路练习滑冰。")
        self.assertEqual(observed, [memory.normalize(query)] * 2)
        self.assertFalse(memory.recall(self.db, "a", "滑冰的地点我提过吗？", NOW)[1:])

    def test_revoke_while_a_recall_is_in_flight(self):
        from assistant import items
        items.initialize(self.db)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE hermes_bindings(account,conversation_id,logical_id)")
        self.db.execute("INSERT INTO hermes_bindings VALUES('a','turn','id')")
        mid = self.add("小杰保管着展会的邀请函。")
        self.db.commit()
        self.idx.refresh(self.db, CLOCK)
        started, proceed = threading.Event(), threading.Event()

        def search(*args):
            started.set()
            proceed.wait(3)
            return {(mid, 1): .99}

        result = []
        query = "展会的邀请函在谁那里？"
        thread = threading.Thread(target=lambda: result.append(recall_for_turn(
            self.path, "a", "id", query, now=NOW, ranker=SimpleNamespace(search=search))))
        thread.start()
        try:
            self.assertTrue(started.wait(3))
            memory.command(self.db, "a", "forget", mid, {}, NOW)
            self.db.commit()
        finally:
            proceed.set()
            thread.join(4)
        self.assertEqual(result, [""])

    def test_pressure_releases_native_model_and_continues_sparse_search(self):
        self.add("小杰保管着展会的邀请函。")
        self.idx.refresh(self.db, CLOCK)
        self.assertTrue(self.search())
        self.idx._pressure = lambda: True
        with self.assertLogs(encoder.__name__, "WARNING"):
            self.assertFalse(self.idx.refresh(self.db, CLOCK))
        self.assertIsNone(self.idx.model)
        self.assertIsNone(self.idx._matrix)
        self.assertFalse(self.search())
        self.assertTrue(memory.recall(self.db, "a", "展会的邀请函谁在保管？", NOW, ranker=self.idx))

    def test_no_download_when_missing_mismatched_or_memory_is_tight(self):
        with patch.dict(os.environ, PA_SENTENCE_MODEL=""):
            self.assertIsNone(encoder.configured(self.path, "a"))
        (self.dir / "model_quantized.onnx").write_bytes(b"not-a-model")
        with patch.dict(os.environ, PA_SENTENCE_MODEL=str(self.dir)), self.assertLogs(encoder.__name__):
            with patch.object(encoder, "_pressure", return_value=True), patch.object(encoder, "SentenceModel") as ctor:
                self.assertIsNone(encoder.configured(self.path, "a"))
                ctor.assert_not_called()
            with patch.object(encoder, "_pressure", return_value=False):
                self.assertIsNone(encoder.configured(self.path, "a"))

    def test_slow_model_start_never_blocks_first_request(self):
        ready, unblock = threading.Event(), threading.Event()

        def load(*_):
            ready.set()
            unblock.wait(3)
            return self.idx

        self.add("窗边摆了一张行程表。")
        self.idx.refresh(self.db, CLOCK)
        with patch.object(encoder, "configured", side_effect=load):
            bg = encoder.BackgroundIndex(self.path, "a")
            self.addCleanup(bg.close)
            self.assertTrue(ready.wait(3))
            try:
                self.assertFalse(bg.search("a", 0, "之前窗边有什么？"))
                self.assertTrue(memory.recall(self.db, "a", "之前窗边有什么？", NOW, ranker=bg))
            finally:
                unblock.set()
            self.assertTrue(bg._loaded.wait(3))
            self.assertTrue(bg.search("a", 0, "之前窗边有什么？"))
            bg.close()
            self.assertFalse(bg.search("a", 0, "之前窗边有什么？"))

    def test_cold_cache_allowance_never_spends_the_heap_or_dirty_pages(self):
        proc, group = self.dir / "proc", self.dir / "groups" / "app"
        (proc / "self").mkdir(parents=True)
        group.mkdir(parents=True)
        (proc / "meminfo").write_text("MemAvailable: 300000 kB\n")
        (proc / "self/cgroup").write_text("0::/app\n")

        def pressure(*, used=34, high=112, swap="0", **overrides):
            for key, value in (("current", used), ("max", 144), ("high", high)):
                (group / ("memory." + key)).write_text(str(value << 20))
            (group / "memory.swap.max").write_text(swap)
            stats = dict(anon=18, kernel=2, file=14, inactive_file=9,
                         shmem=1, file_mapped=1, file_dirty=0, file_writeback=0)
            stats.update(overrides)
            (group / "memory.stat").write_text("".join(f"{k} {v << 20}\n" for k, v in stats.items()))
            return encoder._pressure(starting=True, proc=proc, cgroups=group.parent)

        self.assertFalse(pressure())
        self.assertTrue(pressure(swap="max"))
        self.assertTrue(pressure(high=136))
        self.assertTrue(pressure(file_dirty=3))
        self.assertTrue(pressure(file_writeback=3))
        self.assertTrue(pressure(shmem=4))
        self.assertTrue(pressure(file_mapped=4))
        self.assertTrue(pressure(anon=24))
        self.assertTrue(pressure(kernel=7))
        self.assertTrue(pressure(used=41, file=21))
        self.assertTrue(pressure(used=37, file=17, high=120))
        (proc / "meminfo").write_text("MemAvailable: 100000 kB\n")
        self.assertTrue(pressure())

    def test_memory_reservations_are_local_to_the_process_group(self):
        proc, groups = self.dir / "proc", self.dir / "groups"
        (proc / "self").mkdir(parents=True)
        (groups / "app").mkdir(parents=True)
        (proc / "meminfo").write_text("MemAvailable: 300000 kB\n")
        (proc / "self/cgroup").write_text("0::/app\n")
        (groups / "app/memory.max").write_text(str(144 << 20))

        def pressure(usage, starting=False):
            (groups / "app/memory.current").write_text(str(usage << 20))
            return encoder._pressure(starting=starting, proc=proc, cgroups=groups)

        self.assertFalse(pressure(12, True))
        self.assertTrue(pressure(40, True))
        self.assertTrue(pressure(26, True))
        stat = groups / "app/memory.stat"
        stat.write_text(f"inactive_file {6 << 20}\nfile_dirty 0\n")
        self.assertFalse(pressure(26, True))
        stat.write_text(f"inactive_file {6 << 20}\nfile_dirty {6 << 20}\n")
        self.assertTrue(pressure(26, True))
        stat.write_text(f"inactive_file {80 << 20}\nfile_dirty 0\n")
        self.assertTrue(pressure(40, True))
        stat.write_text(f"file {12<<20}\ninactive_file {7<<20}\nshmem {1<<20}\nfile_mapped {1<<20}\n")
        self.assertFalse(pressure(31, True))
        self.assertTrue(pressure(32, True))
        (groups / "app/memory.high").write_text(str(112 << 20))
        self.assertFalse(pressure(32, True))
        self.assertTrue(pressure(33, True))
        stat.write_text(f"file {12<<20}\ninactive_file {7<<20}\nshmem {4<<20}\nfile_mapped {3<<20}\n")
        self.assertTrue(pressure(31, True))
        stat.write_text(f"file {12<<20}\ninactive_file {7<<20}\nfile_dirty {3<<20}\nfile_writeback {4<<20}\n")
        self.assertTrue(pressure(31, True))
        self.assertFalse(pressure(120))
        self.assertTrue(pressure(138))
        (proc / "meminfo").write_text("MemAvailable: 100000 kB\n")
        self.assertTrue(pressure(12))
