import unittest
from datetime import datetime, timezone
import io
import json
import os
from unittest.mock import patch

try:
    import intelligence
except ModuleNotFoundError as exc:
    if exc.name != "intelligence":
        raise
    intelligence = None


class IntelligenceTests(unittest.TestCase):
    def test_recent_revision_uses_only_distinct_recent_unarchived_targets(self):
        query = "把刚才的邀请写短一点"
        recent = {"id":"board", "title":"桌游", "recent_inputs":["写一封周末桌游邀请"]}
        other = {"id":"budget", "title":"差旅", "recent_inputs":["列一份差旅预算清单"]}
        old = {"id":"old", "title":"去年活动邀请"}
        archived = {"id":"hidden", "archived":True, "recent_inputs":["整理邀请"]}
        directory = [old, recent, other, archived]
        def unexpected(*args):
            self.fail("a clear recent reference should be resolved locally")
        self.assertEqual(intelligence.route(query, directory, model=unexpected),
                         [{"action":"existing", "target":"board", "text":query}])
        ambiguous, = intelligence.route(query, directory + [
            {"id":"museum", "title":"展览", "recent_inputs":["起草展览邀请"]}], model=unexpected)
        self.assertEqual(ambiguous["action"], "clarify")
        self.assertCountEqual(ambiguous["candidates"], ["board", "museum"])

        def classifier(text, catalog):
            self.assertTrue(all("recent_inputs" not in item for item in catalog))
            return {"parts":[{"action":"direct", "text":text}]}
        self.assertEqual(intelligence.route("什么是流星？", directory, model=classifier)[0]["action"], "direct")

    def test_explicit_edit_and_separate_tasks_use_native_directory(self):
        directory = [{"id":"a", "title":"采购提案"}]
        edit = "请校对采购提案的最后一页"
        self.assertEqual(intelligence._explicit_tasks(edit, directory),
                         [{"action":"existing", "target":"a", "text":edit}])
        self.assertIsNone(intelligence._explicit_tasks(edit, directory + [{"id":"b", "title":"采购提案"}]))
        tasks = intelligence._explicit_tasks("两项独立工作：准备展板；设计演出海报", directory)
        self.assertEqual([(t["text"], t["action"]) for t in tasks],
                         [("准备展板","new"), ("设计演出海报","new")])
        self.assertIsNone(intelligence._explicit_tasks("设计一份海报；每项附上报价", directory))
        tasks = intelligence._explicit_tasks("两项独立任务：设计展台，请写一句标语；准备茶会", directory)
        self.assertEqual([t["text"] for t in tasks], ["设计展台，请写一句标语", "准备茶会"])
        tasks = intelligence._explicit_tasks("先策划春游，再单独设计书签", directory)
        self.assertEqual([t["text"] for t in tasks], ["先策划春游", "设计书签"])
        self.assertIsNone(intelligence._explicit_tasks("写一句包含「再单独设计书签」的台词", directory))

    def test_period_work_recap_without_model(self):
        for text in ("生成本周工作小结", "帮我写一份上月的工作总结", "整理昨天的工作小结。"):
            with self.subTest(text=text), patch.dict(os.environ, {"PA_ROUTER_MODEL":"test"}), patch.object(
                intelligence, "_configured_model", side_effect=AssertionError("unexpected model call")
            ):
                part, = intelligence.route(text, [])
                self.assertEqual(part, {"action":"summary", "text":text})
        for text in ("生成本周工作小结模板", "什么是工作小结？", "起草下周工作计划"):
            with self.subTest(text=text):
                self.assertFalse(intelligence._RECAP.search(text))

    def test_model_may_omit_task_framing_but_no_user_instructions(self):
        pairs = [
            ("做一份出游清单；另起一件事，拟一份招聘启事", "做一份出游清单", "拟一份招聘启事"),
            ("两个独立任务：策划校友聚会；设计猫舍", "策划校友聚会", "设计猫舍"),
            ("安排登山路线；另一个任务是撰写产品公告", "安排登山路线", "撰写产品公告"),
            ("以下两项任务：整理访谈；还有一件事，准备展板", "整理访谈", "准备展板"),
        ]
        for text, first, second in pairs:
            with self.subTest(text=text):
                proposal = {"parts":[{"action":"new","text":s} for s in (first, second)]}
                parts = intelligence.route(text, [], model=lambda *_: proposal)
                self.assertEqual([(p["action"],p["text"]) for p in parts], [("new",first),("new",second)])
        for text in ("两个任务必须保密：整理访谈；准备展板", "整理访谈；另一个任务是删掉附件后准备展板",
                     "整理访谈；准备展板，须匿名"):
            proposal = {"parts":[{"action":"new","text":s} for s in ("整理访谈","准备展板")]}
            with self.subTest(text=text):
                part, = intelligence.route(text, [], model=lambda *_: proposal)
                self.assertEqual((part["action"],part["text"]), ("clarify",text))

    def setUp(self):
        self.assertIsNotNone(intelligence, "router and summary module is missing")
        self.conversations = [
            {"id": "glass", "title": "修复彩绘玻璃", "summary": "教堂窗花设计，第二版图纸"},
            {"id": "cello", "title": "大提琴排练", "summary": "核对乐谱与琴弓"},
            {"id": "old", "title": "电影配乐", "archived": True},
            {"id": "main", "title": "主窗口", "kind": "main"},
        ]

    def test_routing_to_recent_activity_and_title(self):
        for text, target in [("把教堂窗花调成蓝色", "glass"), ("大提琴改到周四排练", "cello")]:
            with self.subTest(text=text):
                part, = intelligence.route(text, self.conversations)
                self.assertEqual((part["action"], part["target"], part["text"]), ("existing", target, text))

    def test_underspecified_reference_and_equal_matches_need_a_choice(self):
        for text in ["继续", "把刚才那个再改一改"]:
            part, = intelligence.route(text, self.conversations)
            self.assertEqual(part["action"], "clarify")
            self.assertEqual(set(part["candidates"]), {"glass", "cello"})
        matches = [{"id": key, "title": key + "街道改造"} for key in ("东区", "西区")]
        part, = intelligence.route("街道改造继续推进", matches)
        self.assertEqual(set(part["candidates"]), {"东区", "西区"})

    def test_general_questions_and_work_recap(self):
        for text, action in [("你好呀", "direct"), ("什么是声波干涉？", "direct"),
                             ("统计我上周都完成了哪些事情", "summary"),
                             ("对比这两个项目的进度", "summary"),
                             ("帮我制定一份雨水回收方案", "new")]:
            with self.subTest(text=text):
                part, = intelligence.route(text, self.conversations)
                self.assertEqual(part["action"], action)

    def test_independent_tasks_and_dependent_steps(self):
        parts = intelligence.route("更新大提琴乐谱，另外帮我规划露营装备", self.conversations)
        self.assertEqual([p["action"] for p in parts], ["existing", "new"])
        self.assertIn("露营装备", parts[1]["text"])
        text = "先整理访谈纪要，再把纪要汇总成一份报告"
        part, = intelligence.route(text, self.conversations)
        self.assertEqual((part["action"], part["text"]), ("new", text))

    def test_model_must_preserve_the_original_and_use_active_targets(self):
        text = "调整那份设计"
        def decide(message, candidates):
            return {"parts": [{"action": "existing", "target": "glass", "text": message}]}
        part, = intelligence.route(text, self.conversations, model=decide)
        self.assertEqual(part["target"], "glass")
        for proposed in [
            [{"action": "existing", "target": "old", "text": text}],
            [{"action": "new", "text": "设计"}],
            [{"action": "new", "text": text}, {"action": "new", "text": text}],
            [{"action": "new", "text": "发明的任务"}],
        ]:
            part, = intelligence.route(text, self.conversations, model=lambda *_: {"parts": proposed})
            self.assertEqual((part["action"], part["text"]), ("clarify", text))
        def unavailable(*_):
            raise TimeoutError()
        part, = intelligence.route(text, self.conversations, model=unavailable)
        self.assertEqual((part["action"], part["text"]), ("clarify", text))

    def test_configured_completion_validates_reply_and_filters_model_metadata(self):
        config = {
            "PA_ROUTER_URL": "http://127.0.0.1:8831/v1/chat/completions",
            "PA_ROUTER_MODEL": "dev-router", "PA_ROUTER_API_KEY": "synthetic-local-key",
        }
        text = "核实一下拉弦力度"
        output = {"parts": [{"action": "existing", "text": text, "target": "cello"}]}
        def upstream(request, timeout):
            body = json.loads(request.data)
            self.assertEqual(body["model"], "dev-router")
            supplied = json.loads(body["messages"][-1]["content"])
            self.assertEqual({c["id"] for c in supplied["candidates"]}, {"glass", "cello"})
            self.assertNotIn("credential", str(supplied["candidates"]))
            reply = {"choices": [{"message": {"content": json.dumps(output)}}]}
            return io.BytesIO(json.dumps(reply).encode())
        self.conversations[0]["credential"] = "synthetic"
        with patch.dict(os.environ, config), patch("urllib.request.urlopen", upstream):
            part, = intelligence.route(text, self.conversations)
            self.assertEqual((part["action"], part.get("target")), ("existing", "cello"))
        reply = {"choices": [{"message": {"content": json.dumps(output)}}]}
        responses = [TimeoutError(), io.BytesIO(json.dumps(reply).encode())]
        with patch.dict(os.environ, config), patch("urllib.request.urlopen", side_effect=responses):
            part, = intelligence.route(text, self.conversations)
            self.assertEqual((part["action"], part.get("target")), ("existing", "cello"))
        with patch.dict(os.environ, config), patch("urllib.request.urlopen", side_effect=TimeoutError()):
            part, = intelligence.route(text, self.conversations)
            self.assertEqual((part["action"], part["text"]), ("clarify", text))

    def test_general_question_and_nonindependent_clauses(self):
        for text in ["准备维修灯具用的配件清单，并注明每项规格", "为玻璃制作清单；每项附上加工公差"]:
            with self.subTest(text=text):
                self.assertEqual(len(intelligence.route(text, self.conversations)), 1)
        part, = intelligence.route("今天天气怎么样？", self.conversations)
        self.assertEqual(part["action"], "direct")

    def test_recap_does_not_treat_intentions_or_reported_speech_as_user_actions(self):
        def row(key, text):
            return dict(id=key, text=text, role="user", conversation_id="demo", created_at="2026-12-08T01:00:00Z")
        result = intelligence.summarize([
            row("a", "小彭说他已经提交了材料"), row("b", "我想把报价发给你了结此事"),
            row("c", "我已向吴工核对数量"), row("d", "我讨论了下周的选题"),
        ], "2026-12-09T01:00:00Z", "UTC")
        completed = result["text"].split("讨论、计划与更正")[0]
        self.assertIn("核对数量", completed)
        self.assertNotIn("小彭", completed)
        self.assertNotIn("我想", completed)

    def test_summary_time_actor_provenance_and_mirrors(self):
        def row(key, text, role="user", at="2026-12-08T02:00:00Z", **attrs):
            return dict(id=key, text=text, role=role, conversation_id="glass", created_at=at, **attrs)
        rows = [
            row("prev", "我提交了旧报告", at="2026-12-06T15:59:59Z"),
            row("first", "我已经交付色样", at="2026-12-06T16:00:00Z"),
            row("mirror", "我已经交付色样", source_id="first"),
            row("draft", "我已生成采购邮件草稿", "assistant"),
            row("todo", "下周打算购买玻璃"),
            row("later", "我完成了修复", at="2026-12-12T00:00:00Z"),
        ]
        report = intelligence.summarize(rows, "2026-12-11T10:00:00Z", "Asia/Shanghai")
        self.assertEqual(set(report["sources"]), {"first", "draft", "todo"})
        for snippet in ["2026-12-07", "2026-12-11", "Asia/Shanghai", "邮件草稿"]:
            self.assertIn(snippet, report["text"])
        self.assertEqual(report["text"].count("已经交付色样"), 1)
        self.assertIn("用户", report["text"].split("已经交付色样")[0])

    def test_correction_replaces_earlier_statement_only(self):
        def row(i, text, **attrs):
            return dict(id=str(i), created_at=f"2026-12-08T0{i}:00:00Z",
                        conversation_id="glass", role="user", text=text, **attrs)
        rows = [row(1, "我已经发了报价"), row(2, "我已经送出样品"),
                row(3, "更正，报价还没发", corrects_id="1")]
        result = intelligence.summarize(rows, "2026-12-09T00:00:00Z", "UTC")
        self.assertNotIn("我已经发了报价", result["text"])
        self.assertEqual(set(result["sources"]), {"2", "3"})

    def test_empty_unread_and_last_week(self):
        now = datetime(2026, 12, 8, tzinfo=timezone.utc)
        result = intelligence.summarize([], now, "UTC", query="上周")
        self.assertIn("2026-11-30", result["text"])
        self.assertIn("2026-12-06", result["text"])
        self.assertIn("没有找到已完成记录", result["text"])
        result = intelligence.summarize([], now, "UTC", missing=["彩绘玻璃"])
        self.assertIn("彩绘玻璃", result["text"])
        self.assertNotIn("没有找到已完成记录", result["text"])

    def test_explicit_comparison_scopes_to_named_projects_including_archived(self):
        rows = [
            {"id": "b", "title": "预算评审", "kind": "child"},
            {"id": "r", "title": "阅读笔记", "kind": "child", "archived": True},
            {"id": "t", "title": "旅行规划", "kind": "child", "summary": "参考预算及阅读笔记"},
            {"id": "m", "title": "主会话", "kind": "main"},
        ]
        scope = intelligence.summary_scope("比较预算和阅读这两个项目的进展", rows)
        self.assertEqual(set(scope["ids"]), {"b", "r"})
        self.assertFalse(scope["needs_choice"])
        plain = intelligence.summary_scope("比较这两个项目的进展", rows)
        self.assertTrue(plain["needs_choice"])
        self.assertEqual(set(plain["candidates"]), {"b", "r", "t"})
        self.assertIsNone(intelligence.summary_scope("这周我都做了什么", rows)["ids"])
        self.assertTrue(intelligence.summary_scope("比较预算与未登记的造船项目", rows)["needs_choice"])
        self.assertTrue(intelligence.summary_scope("比较预算和旅行", rows + [
            {"id": "b2", "title": "其他预算安排", "kind": "child"}
        ])["needs_choice"])


if __name__ == "__main__":
    unittest.main()
