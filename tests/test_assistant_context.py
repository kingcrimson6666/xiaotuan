import unittest
from assistant.context import compose

class ContextTests(unittest.TestCase):
    def test_context_groups(self):
        fact=dict(text="技术问题详细解释",source_id="s",at="2026-09-01",verified_at="2026-09-02",kind="preference",slot="style:技术")
        s=compose([fact],[])
        self.assertIn("2026-09-02",s)
        self.assertIn("已确认的表达偏好",s)
        self.assertIn("PA-RECALL-V1",s)
        self.assertEqual(compose([],[]),"")
        self.assertIn('"类别":"历史资料"',compose([{**fact,"kind":"fact"}],[]))
        self.assertIn("先询问",compose([{**fact,"ambiguous":True}],[]))
