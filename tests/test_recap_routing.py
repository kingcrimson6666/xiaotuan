import os
import unittest
from unittest.mock import patch

import intelligence


class RecapRoutingTests(unittest.TestCase):
    def test_outer_request_controls_recap_routing(self):
        cases = [
            ("本周的周报怎么写？", "direct"),
            ("本周工作总结一般怎么写？", "direct"),
            ("“这周我做了什么”这句话用英语怎么说？", "direct"),
            ("我的周报模板应该有哪些栏目？", "direct"),
            ("如果周五发了周报，周回顾里应该怎么写？", "direct"),
            ("周回顾通常要写哪几项？", "direct"),
            ("周回顾要写什么？", "direct"),
            ("周报要写哪几个方面？", "direct"),
            ("我上周提交的周报里有哪些栏目？", "summary"),
            ("请问本周工作小结一般应该怎么写？", "direct"),
            ("本周工作总结模板包含哪些栏目？", "direct"),
            ("周报模板通常包括哪几部分？", "direct"),
            ("请把“这周我都做了什么？”翻译成英语。", "direct"),
            ("翻译成英文：「列出近七天我处理过的事项」。", "direct"),
            ("总结一下本周的工作", "summary"),
            ("按周报模板总结我本周完成的任务", "summary"),
            ("给我做一份本周工作总结模板", "new"),
            ("生成本周周报模板", "new"),
        ]
        for configured in (False, True):
            with patch.dict(os.environ, {"PA_ROUTER_MODEL": "test" if configured else "",
                                         "PA_ROUTER_URL": ""}), patch.object(
                intelligence, "_configured_model",
                side_effect=lambda text, _: {"parts": [{"action": "new", "text": text}]}
            ):
                for text, expected in cases:
                    with self.subTest(text=text, configured=configured):
                        part, = intelligence.route(text, [])
                        self.assertEqual((part["action"], part["text"]), (expected, text))

    def test_mixed_request_retains_independent_work(self):
        text = "本周周报怎么写？另外帮我起草搬家清单"
        parts = intelligence.route(text, [])
        self.assertEqual([(p["action"], p["text"]) for p in parts],
                         [("direct", "本周周报怎么写？"), ("new", "帮我起草搬家清单")])

    def test_offline_reference_recent_activity_and_capabilities(self):
        cases = [("那一件现在做到哪了", "clarify"), ("盘点近三天我处理过的工作", "summary"),
                 ("你能做哪些事？", "direct")]
        for text, expected in cases:
            with self.subTest(text=text):
                part, = intelligence.route(text, [{"id": "a", "title": "阅读"}, {"id": "b", "title": "预算"}])
                self.assertEqual(part["action"], expected)
