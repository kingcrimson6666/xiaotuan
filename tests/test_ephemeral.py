import unittest
from deploy.turn_overlay import transform

class EphemeralTest(unittest.TestCase):
    def test_refuse_unrecognized_hermes(self):
        with self.assertRaises(ValueError):
            transform("ext_prefetch_cache = untrusted")

    def test_ephemeral_payloads(self):
        from deploy.turn_overlay import wire_copy
        text={"content":"用户原话"}
        wire_copy(text,"PA-RECALL-V1 需要遗忘的资料",lambda m,p:m,None)
        self.assertIn("需要遗忘",text["content"])
        parts=[{"type":"text","text":"原文"}]
        wire={"content":list(parts)}
        wire_copy(wire,"PA-RECALL-V1 需要遗忘的资料",lambda m,p:m,None)
        self.assertEqual(len(wire["content"]),2)
        self.assertEqual(len(parts),1)
        self.assertEqual(wire["content"][0]["text"],"原文")
