"""Offline execution against fixed answers, no live services."""
from pathlib import Path
import os
import sys
import unittest
import tempfile
import threading

from security.compute import ComputeClient, execute_once, serve_compute
from security.compute_worker import rows_from, evaluate, weekly

TABLE="编号,任务,截止日期,状态\n1,会议纪要,2026-12-13,进行中\n2,合同,2026-12-16,未完成\n\n3,需求,2026-12-17,待办\n1,会议纪要,2026-12-13,已完成\n4,出差,2026-12-18,进行中\n"


class Rules(unittest.TestCase):
    def test_week_uses_last_revision_and_strictly_earlier_dates(self):
        self.assertEqual(weekly(rows_from(TABLE),"2026-12-17"),
                         {"total":4,"completed":1,"overdue":1,"due_today":1,"undated":0})
        with self.assertRaises(ValueError):
            weekly(rows_from(TABLE.replace("2026-12-16","2026-13-11")),"2026-12-17")
        self.assertEqual(weekly(rows_from(TABLE.replace("2026-12-16","")),"2026-12-17")["undated"],1)

    def test_subset(self):
        self.assertEqual(evaluate("result = sum(int(row['数量']) for row in rows)",[{"数量":"3"},{"数量":"4"}]),7)
        self.assertEqual(evaluate("x = [1, 4, 9]\nresult = {'最大值':max(x)}",[]),{"最大值":9})
        for program in ("import os","result = open('a')","result = rows.__class__","while True: pass",
                        "result = eval('3')", "result = 2 ** 100", "print('123')", "result = 'a' * 100000"):
            with self.subTest(program=program), self.assertRaises(ValueError):
                evaluate(program,[])

    def test_invalid_input(self):
        for text in ("a,a\n1,2","one,two\nx","a\n1,2","a,\n1,2","", "x\n\0"):
            with self.assertRaises(ValueError):
                rows_from(text)


@unittest.skipUnless(sys.platform=="linux" and os.geteuid()!=0, "Requires unprivileged Linux with seccomp")
class Sandbox(unittest.TestCase):
    def test_os_restrictions_and_ipc(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"compute.sock"
            with serve_compute(path,os.getuid()) as server:
                thread=threading.Thread(target=server.serve_forever,daemon=True)
                thread.start()
                try:
                    client=ComputeClient(path)
                    actual=client("pa_weekly",{"as_of":"2026-12-17"},TABLE)
                    self.assertEqual(actual["result"]["completed"],1)
                    self.assertEqual(actual["isolation"],"linux-seccomp")
                    result=client("pa_python",{"program":"result = len(rows)"},TABLE)
                    self.assertEqual(result["result"],5)
                finally:
                    server.shutdown()
                    thread.join(2)

    def test_cancel_and_recover(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(InterruptedError):
            execute_once({"name":"pa_weekly","args":{"as_of":"2026-12-17"},"text":TABLE},cancel=stop)
        from unittest.mock import patch
        import subprocess
        task={"name":"pa_weekly","args":{"as_of":"2026-12-17"},"text":TABLE}
        stop.clear()
        processes=[]
        real_popen=subprocess.Popen
        def cancel_active(*args,**kwargs):
            processes.append(real_popen(*args,**kwargs))
            stop.set()
            return processes[-1]
        with patch("security.compute.subprocess.Popen",side_effect=cancel_active):
            with self.assertRaises(InterruptedError):
                execute_once(task,cancel=stop)
        self.assertIsNotNone(processes[0].poll())
        self.assertEqual(execute_once(task,timeout=0),{"error":"timeout"})
        for program in ("result = open('a')","result = [i for i in range(1000000)]"):
            self.assertIn("error",execute_once({"name":"pa_python","args":{"program":program},"text":TABLE}))
        self.assertEqual(execute_once({"name":"pa_python","args":{"program":"result = 11+4"},"text":TABLE})["result"],15)
