"""Protocol checks run before enabling a tool schema for any tenant."""
import copy
import json
import unittest

from security.model_proxy import _validated_body
from security.tool_protocol import ToolStream, schemas, parse_call, ProtocolError


class TestSafeProtocol(unittest.TestCase):
    def setUp(self):
        self.names = ("pa_probe",)
        self.q = {"model":"fixture", "messages":[{"role":"user","content":"check"}],
                  "tools":schemas(self.names)}
        self.call = {"id":"call_a", "type":"function",
                     "function":{"name":"pa_probe","arguments":'{"value":13}'}}

    def body(self):
        return json.loads(_validated_body(self.q, "fixture", allowed_tools=self.names))

    def test_closed_by_default_and_exact_definitions(self):
        with self.assertRaises(ValueError):
            _validated_body(self.q, "fixture")
        body = self.body()
        self.assertEqual(body["tools"], schemas(self.names))
        self.q["tools"][0]["function"]["description"] = "different"
        with self.assertRaises(ValueError):
            self.body()

    def test_function_and_result_same_turn(self):
        self.q["messages"].extend([{"role":"assistant","content":None,"tool_calls":[self.call]},
                                   {"role":"tool","tool_call_id":"call_a","content":"42"}])
        self.assertEqual(self.body()["messages"][-1]["content"], "42")
        self.q["messages"][-1]["tool_call_id"] = "other"
        with self.assertRaises(ValueError):
            self.body()
        self.q["messages"].pop()
        with self.assertRaises(ValueError):
            self.body()

    def test_plain_text_result_and_unsupported_tool_are_not_calls(self):
        for value in (True, "13", 999999, None):
            bad = copy.deepcopy(self.call)
            bad["function"]["arguments"] = json.dumps({"value":value})
            with self.assertRaises(ProtocolError):
                parse_call(bad, self.names)
        with self.assertRaises(ProtocolError):
            parse_call(self.call, ())
        for args in ('{"value":1,"value":2}', '{"value":1,"device":"A"}','NaN'):
            self.call["function"]["arguments"] = args
            with self.assertRaises(ProtocolError):
                parse_call(self.call, self.names)

    def test_fragments_do_not_execute(self):
        acc = ToolStream(self.names)
        for fragment in [
                {"index":0,"id":"call_a","type":"function","function":{"name":"pa_probe","arguments":""}},
                {"index":0,"function":{"arguments":'{"value":'}},
                {"index":0,"function":{"arguments":"13}"}}]:
            acc.feed({"tool_calls":[fragment]})
        with self.assertRaises(ProtocolError):
            acc.finish("stop")
        self.assertEqual(acc.finish("tool_calls"), [self.call])
        with self.assertRaises(ProtocolError):
            ToolStream(self.names).finish("tool_calls")
