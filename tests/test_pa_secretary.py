"""End-to-end examples with a real outbox, a deterministic clock and isolated histories."""
import unittest
from datetime import datetime, timedelta

from assistant_support import Fixture


def at(day, hhmm):
    return f"2026-11-{day:02}T{hhmm}:00+08:00"


COMMITMENT = ("我答应小林在周五 15 点的评审前把繁星预算给她。帮我跟进，"
              "提前一天上午 9 点提醒，先整理一份草稿。")
DELIVERY = "云帆周五15点交付汇报，帮我跟进，先准备一份草稿，缺报价，准备需半天"


class Secretary(unittest.TestCase):
    def fresh(self):
        f = Fixture()
        self.addCleanup(f.close)
        f.set_time(at(2, "10:00"))
        return f

    def say(self, f, text, thread="工作", request_id="one"):
        if thread == "main":
            f.engine.submit("a", request_id, f.store.open("a")["main_id"], text, timezone="Asia/Shanghai")
        else:
            f.replay(f.send(thread, text))
        f.drain()
        self.assertFalse(f.state()["failed_inputs"])
        return f.state()["items"]

    def test_routing_cannot_change_the_meaning_of_a_postscript(self):
        from assistant import memory

        fact = "松竹项目的负责人是小向。"
        msg = "能举两个项目分工的例子吗？顺便说一句，" + fact + "仅回复收到，不使用工具。"
        for thread in ("main", "项目"):
            with self.subTest(thread=thread):
                f = self.fresh()
                self.assertFalse(self.say(f, msg, thread))
                f.restart()
                f.drain()
                one, = f.state()["memories"]
                self.assertEqual((one["text"], one["slot"]), (fact, "lead:松竹:负责人"))
                with f.store.tx() as db:
                    source = db.execute("SELECT text FROM records WHERE account=? AND id=?",
                                        ("a", one["source_id"])).fetchone()
                    self.assertIn(fact, source[0])
                    self.assertEqual([r["text"] for r in memory.recall(
                        db, "a", "松竹项目谁负责？", f.now.isoformat())], [fact])
                f.cmd("forget", one["id"])
                self.say(f, "换一个问题好吗？另外，" + fact, thread, request_id="two")
                self.assertFalse(f.state()["memories"])

    def test_partial_router_text_cannot_turn_fiction_or_a_refusal_into_a_fact(self):
        for prefix in ("这是段小说，能举个例子吗？", "请不要记住，你觉得呢？", "假设我搬家了呢？",
                       "同事说，天气怎样？", "带着工资单怎么报销？"):
            with self.subTest(prefix=prefix):
                f = self.fresh()
                self.assertFalse(self.say(f, prefix + "另外，我住在扬州。", "main"))
                f.restart()
                f.drain()
                self.assertFalse(f.state()["memories"])
                self.assertFalse(f.active_triggers())

    def test_exact_delivery_once_in_both_intakes(self):
        for thread in ("main", "会议"):
            for cue, clock in (("提前半小时提醒我", "08:30"), ("提前30分钟提醒我", "08:30"),
                               ("8点半提醒我", "08:30"), ("提前15分钟通知我", "08:45"),
                               ("提前一刻钟提醒我", "08:45")):
                with self.subTest(thread=thread, cue=cue):
                    f = self.fresh()
                    item, = self.say(f, f"明天上午9点开会，{cue}。", thread)
                    self.assertEqual(item["remind_at"], at(3, clock))
                    self.assertEqual(item["due_at"], at(3, "09:00"))
                    f.restart()
                    f.set_time((datetime.fromisoformat(at(3, clock)) - timedelta(seconds=1)).isoformat())
                    f.drain()
                    self.assertEqual(f.deliveries(), [])
                    for time in (clock, "09:00"):
                        f.set_time(at(3, time))
                        f.drain()
                        self.assertEqual([d["item_id"] for d in f.deliveries()], [item["id"]])

    def test_relative_and_explicit_times(self):
        for msg, day, clock in (
            ("半个小时后叫我去拿快递", 2, "10:30"),
            ("一个半小时后提醒我收衣服", 2, "11:30"),
            ("明天上午十点半开会，提前一个半小时提醒我", 3, "09:00"),
            ("明天晚上八点半开会，提前一小时十五分钟通知我", 3, "19:15"),
            ("明天下午3点开会，2点半提醒我", 3, "14:30"),
            ("明天8点提醒我9点去体检", 3, "08:00"),
            ("明天9点开会，今天晚上八点提醒我", 2, "20:00"),
            ("明天10点到点叫我交稿", 3, "10:00"),
            ("明天11点别让我忘了取钥匙", 3, "11:00"),
        ):
            with self.subTest(msg=msg):
                item, = self.say(self.fresh(), msg)
                self.assertEqual((item["status"], item["remind_at"]), ("active", at(day, clock)))

    def test_underspecified_or_conflicting_lead_never_defaults_to_event(self):
        for cue in ("提前一会儿提醒我", "提前几分钟提醒我", "提前半小时或者一小时提醒我",
                    "提前一个工作日提醒我", "提前90秒提醒我", "提前一天晚上8点和当天8点提醒我"):
            with self.subTest(cue=cue):
                f = self.fresh()
                item, = self.say(f, "周五上午9点开会，" + cue)
                self.assertEqual(item["status"], "needs_time")
                self.assertFalse(f.active_triggers())
                f.set_time(at(6, "09:00"))
                f.drain()
                self.assertFalse(f.deliveries())

    def test_reminders_are_first_person_positive_requests(self):
        for msg in ("明天九点通知小王", "明天9点别通知我", "不要明天9点提醒我", "别叫我明天9点开会",
                    "小林说好了，周五交预算", "他提醒我明天9点开会", "如何让你明天9点提醒我", "转述：半小时后叫我",
                    "我和小陈没有约好明天10点交预算", "别人说“明天9点提醒我”"):
            with self.subTest(msg=msg):
                self.assertFalse(self.say(self.fresh(), msg))

    def test_reschedule_lead_and_second_week_use_current_deadline(self):
        f = self.fresh()
        self.say(f, "云帆周五15点开会，提前半小时提醒我")
        shifted, = self.say(f, "云帆那场会议改到周四10点。", "讨论")
        self.assertEqual(shifted["remind_at"], at(5, "09:30"))
        f = self.fresh()
        self.say(f, "每周五15点开会，提前半小时提醒我")
        for d in (6, 13):
            f.set_time(at(d, "14:30"))
            f.drain()
            self.assertEqual(len(f.deliveries()), 1 + (d - 6) // 7)
            self.assertEqual(f.state()["items"][0]["due_at"], at(d + 7, "15:00"))

    def test_equivalent_promises_stay_pending(self):
        for text in ("我答应小林周五15点前把预算发给她。", "我跟小林说好了，周五15点前把预算发给她。",
                     "我和小林约好了周五15点前交预算。"):
            with self.subTest(text=text):
                f = self.fresh()
                item, = self.say(f, text)
                self.assertEqual((item["owner"], item["recipient"]), ("我", "小林"))
                self.assertEqual((item["status"], item["due_at"]), ("pending", at(6, "15:00")))
                self.assertIn("预算", item["title"])
                self.assertFalse(item["scope"])
                f.set_time(at(6, "15:00"))
                f.drain()
                self.assertFalse(f.deliveries())

    def test_confirmed_receipt_closes_only_the_matching_commitment(self):
        for msg in ("繁星预算小林已经收到了。", "小林已收到繁星预算。", "繁星预算已经发给小林了。"):
            with self.subTest(msg=msg):
                f = self.fresh()
                first, = self.say(f, COMMITMENT)
                self.say(f, COMMITMENT.replace("繁星", "云帆"), "另一项目")
                f.set_time(at(3, "11:00"))
                items = self.say(f, msg, "验收")
                self.assertEqual({i["project"]: i["status"] for i in items},
                                 {"繁星": "completed", "云帆": "active"})
                f.restart()
                f.set_time(at(5, "09:00"))
                f.drain()
                self.assertEqual(len(f.deliveries()), 1)
                self.assertNotEqual(f.deliveries()[0]["item_id"], first["id"])

    def test_no_false_completions(self):
        for msg in ("收到了", "小林还没收到繁星预算。", "小林已经收到繁星预算了吗？", "小林已收到云帆预算",
                    "繁星预算小陈已经收到了。", "繁星报价已收到。", "繁星合同已发给小林", "我已经发给小林其他项目的合同"):
            with self.subTest(msg=msg):
                f = self.fresh()
                self.say(f, COMMITMENT)
                item, = self.say(f, msg)
                self.assertEqual(item["status"], "active")
                self.assertEqual(item["remind_at"], at(5, "09:00"))

    def test_busy_intervals_work_in_either_arrival_order(self):
        for msg in ("周五全天开会", "周五上午9点到12点开会。", "周五上午九点有客户评审会，开到中午十二点。",
                    "周五上午没空。", "周五11:30-13:00有会", "周五上午十点有会"):
            for first in (False, True):
                with self.subTest(msg=msg, first=first):
                    f = self.fresh()
                    if not first:
                        item, = self.say(f, DELIVERY)
                        self.assertIn("11-06T09:00", item["plan"][0])
                    self.say(f, msg, "日程")
                    f.restart()
                    if first:
                        self.say(f, DELIVERY)
                    item, = f.state()["items"]
                    self.assertIn("11-05T13:00", item["plan"][0])
                    self.assertEqual(item["due_at"], at(6, "15:00"))

    def test_unrelated_nonconflicts_do_not_touch_existing_plan(self):
        for msg in ("周五下午一点到两点有会", "周五9点到10点没会", "周五上午有会吗？", "周五9点到12点有空"):
            with self.subTest(msg=msg):
                f = self.fresh()
                item, = self.say(f, DELIVERY)
                current, = self.say(f, msg, "日程")
                self.assertEqual(current, item)

    def test_move_cancel_and_forget_calendar_data_keep_the_grant(self):
        f = self.fresh()
        before, = self.say(f, DELIVERY)
        held, = self.say(f, "周五上午九点到十点开会", "日历")
        self.assertNotEqual(held["plan"], before["plan"])
        moved, = self.say(f, "周五上午九点到十点的会议改到周四下午3点到4点", "日历")
        self.assertEqual(moved["plan"], before["plan"])
        self.say(f, "周五上午11点有会", "日历")
        cancelled, = self.say(f, "取消周五上午11点的会议", "日历")
        self.assertEqual(cancelled["plan"], before["plan"])
        self.say(f, "周五上午没空", "日历")
        f.cmd("disable_source", f.child("日历"))
        f.restart()
        current, = f.state()["items"]
        for key in ("id", "plan", "remind_at", "due_at", "scope", "draft", "artifacts"):
            self.assertEqual(current[key], before[key], key)

    def test_two_deadlines_and_a_higher_priority_fit_without_overlap(self):
        f = self.fresh()
        self.say(f, DELIVERY)
        two = self.say(f, DELIVERY.replace("云帆", "春雨") + "，优先处理", "项目二")
        slots = {i["project"]: (i["plan_start"], i["plan_end"]) for i in two}
        self.assertEqual(slots, {"云帆": (at(5, "13:00"), at(5, "17:00")),
                                 "春雨": (at(6, "09:00"), at(6, "13:00"))})
        urgent = next(i for i in two if i["project"] == "春雨")
        f.cmd("complete", urgent["id"])
        f.restart()
        remaining, = [i for i in f.state()["items"] if i["status"] == "active"]
        self.assertEqual(remaining["plan_start"], at(6, "09:00"))

    def test_known_duration_can_use_a_shorter_gap(self):
        f = self.fresh()
        self.say(f, "周五9点到10点半有会", "会议")
        task, = self.say(f, DELIVERY.replace("半天", "一个半小时").replace("15点", "12点"))
        self.assertEqual((task["plan_start"], task["plan_end"]), (at(6, "10:30"), at(6, "12:00")))

    def test_untrusted_sources_cannot_block_time(self):
        f = self.fresh()
        before, = self.say(f, DELIVERY)
        for msg in ("如果周五上午没空怎么办", "不记这段，周五9点到12点开会", "他要周五上午9点开会",
                    "例如，周五上午九点有会", "引用：周五出差"):
            current, = self.say(f, msg, "资料")
            self.assertEqual(current, before)

    def test_timezone_and_dst(self):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        from assistant.scheduling import timing

        now = datetime.fromisoformat("2026-03-05T08:00:00+08:00")
        try:
            ZoneInfo("America/New_York")
        except ZoneInfoNotFoundError:
            # Bare Windows installations must ask for the offset, never guess.
            with self.assertRaisesRegex(ValueError, "UTC"):
                timing("纽约时间2026年3月8日凌晨3点提醒我出门", now)
            return
        due, when, _, _ = timing("纽约时间2026年3月8日凌晨3点开会，提前半小时提醒我", now)
        self.assertEqual((due.isoformat(), when.isoformat()),
                         ("2026-03-08T03:00:00-04:00", "2026-03-08T01:30:00-05:00"))
        with self.assertRaises(ValueError):
            timing("纽约时间2026年3月8日凌晨2点半提醒我出门", now)
        with self.assertRaises(ValueError):
            timing("纽约时间2026年11月1日凌晨1点提醒我出门", now)
