"""Multi-session grounding, version boundaries, and retrieval exclusions."""
import sqlite3
import unittest
from unittest.mock import patch

from assistant import memory

NOW = "2026-12-01T10:00:00+08:00"


class WorkspaceHistory(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        memory.initialize(self.db)

    def put(self, sid, text, date="2026-08-01", owner="a", role="user"):
        return memory.ingest(self.db, owner, "chat" + sid, sid, role, text, date + "T10:00:00+08:00")

    def ask(self, query, owner="a"):
        return memory.recall(self.db, owner, query, NOW)

    def ids(self, query, owner="a"):
        return [row["source_id"] for row in self.ask(query, owner)]

    def test_rephrasing_with_nearby_distractors(self):
        self.put("review", "给客户的方案要先让小林过目，再对外发送。")
        self.put("hotel", "上次去杭州出差，我订了湖滨的青岚酒店。")
        self.put("finance", "我同事陈晨负责审核差旅报销单。")
        self.put("launch", "秋季发布会的场地选了滨江艺术中心。")
        self.put("noise", "上回聚餐定在西湖边上。")
        self.put("meeting", "上次去上海出差，在公司开会。")
        for sid, q in (("review", "发给甲方之前，得先找谁把关？"), ("hotel", "上回去杭城，住宿选的哪儿？"),
                       ("finance", "出差费用得找谁签字？"), ("launch", "上回新品亮相的地点定在哪儿？")):
            with self.subTest(query=q):
                self.assertEqual(self.ids(q)[:1], [sid])

    def test_off_topic_answers_and_absent_details(self):
        self.put("travel", "我出差在武汉住了一周，住在云鹤酒店。")
        self.put("payment", "白云项目的合同款上周到账。")
        self.put("future", "小陈负责审核差旅报销单。")
        for q in ("在厦门出差住的哪家宾馆？", "海星项目回款了没有？", "我的报销金额是多少？", "上回出差机票多少钱？"):
            with self.subTest(query=q):
                self.assertFalse(self.ask(q))

    def test_separate_months_and_late_event_reports(self):
        for i, text in enumerate(("七月我去青岛出差了。", "八月我也在青岛出差。", "我在青岛出差了。", "十月我去了青岛出差。")):
            self.put(str(i), text, f"2026-{i+7:02}-12")
        self.put("late", "八月我第二次去青岛出差。", "2026-11-25")
        self.assertEqual(set(self.ids("八月和九月我去青岛出差几次？")), {"1", "2", "late"})
        self.assertEqual(set(self.ids("我在八月去青岛出差几次？")), {"1", "late"})
        self.assertEqual(set(self.ids("我在7月至9月去青岛出差几次？")), {"0", "1", "2", "late"})
        self.assertFalse(self.ids("我这个月去过青岛出差几次？"))

    def test_identical_reports_require_a_distinct_explicit_day(self):
        for key, date in (("first", "2026-11-27"), ("second", "2026-11-30"), ("echo", "2026-11-30")):
            self.put(key, "我昨天在苏州参加了面试。", date)
            self.put("copy" + key, "我在南京参加了面试。", date)
        results = self.ids("过去七天我在苏州参加了几次面试？")
        self.assertEqual(len(results), 2)
        self.assertIn("first", results)
        self.assertEqual(len(self.ids("过去七天我在南京参加了几次面试？")), 1)

    def test_reappointment_is_distinct_from_a_continuous_assignment(self):
        self.put("before", "秋荷项目负责人是小菲。", "2026-08-10")
        self.put("interim", "秋荷项目负责人是小蒙。", "2026-09-01")
        self.put("after", "秋荷项目负责人是小菲。", "2026-10-01")
        rows = self.ask("8月和10月秋荷项目负责人分别是谁？")
        self.assertEqual({r["source_id"]: r["periods"] for r in rows}, {"before": [1], "after": [2]})
        self.assertEqual(self.ask("10月和11月秋荷项目负责人分别是谁？")[0]["periods"], [1, 2])

    def test_move_is_effective_on_its_own_day_not_the_message_day(self):
        self.put("first", "我住在杭州。", "2026-09-01")
        move = self.put("move", "我上周三搬到了苏州。", "2026-11-30")
        self.put("travel", "上周四我搬到了南京的酒店。", "2026-11-30")
        self.assertEqual(self.ids("11月24日我住在哪里？"), ["first"])
        self.assertEqual(self.ids("11月25日我住在哪里？"), ["move"])
        self.assertEqual(self.ids("我现在住在哪里？"), ["move"])
        # A retained legacy row can be indexed without opening the chat again.
        self.db.execute("UPDATE pa_mem_facts SET slot='',valid_from=valid_from+5*86400 WHERE id=?", (move,))
        self.db.execute("UPDATE pa_mem_facts SET valid_to=NULL WHERE source_id='first'")
        memory.rebuild(self.db, "a")
        self.assertEqual(self.ids("11月25日我住在哪里？"), ["move"])
        memory.command(self.db, "a", "disable_source", "chatmove", {}, NOW)
        self.assertEqual(self.ids("11月24日我住在哪里？"), ["first"])
        self.assertFalse(self.ids("我现在住在哪里？"))

    def test_unrelated_date_never_backdates_a_residence(self):
        self.put("first", "我住在杭州。", "2026-09-01")
        self.put("recent", "我现在住在苏州，昨天整理了书房。", "2026-11-30")
        self.assertEqual(self.ids("11月29日我住在哪里？"), ["first"])
        self.assertEqual(self.ids("11月30日我住在哪里？"), ["recent"])
        self.put("room", "我现在已经搬到合肥了。", "2026-12-01")
        self.assertEqual(self.ids("我现在住在哪里？"), ["room"])
        self.assertEqual(self.ids("11月30日我住在哪里？"), ["recent"])
        self.assertFalse(memory.residence_question("我同事现在住在哪里？"))

    def test_two_project_versions_keep_the_question_order(self):
        self.put("first", "云岫项目负责人是小季。", "2026-07-01")
        self.put("second", "云岫项目从十月起由小简负责。", "2026-10-01")
        self.put("third", "云岫项目负责人是小聂。", "2026-11-05")
        result = self.ask("八月和十月，云岫项目的负责人分别是谁？")
        self.assertEqual({r["source_id"]: r["periods"] for r in result}, {"first": [1], "second": [2]})
        self.assertEqual(self.ids("云岫项目负责人是谁？"), ["third"])

    def test_single_project_role_uses_timeline_without_scanning_vectors(self):
        self.put("first", "云岫项目负责人是小季。", "2026-07-01")
        self.put("other", "云岫项目对接人是小聂。", "2026-08-01")
        self.put("foreign", "云岫项目负责人是小简。", "2026-10-15", owner="b")
        current = self.put("next", "云岫项目从十月起由小林负责。", "2026-11-01")
        with (patch.object(memory.word_vectors, "similar", side_effect=AssertionError("word index")),
              patch.object(memory, "_semantic_hints", side_effect=AssertionError("sentence index")),
              patch.object(memory, "_candidates", side_effect=AssertionError("general search"))):
            self.assertEqual(self.ids("云岫项目负责人是谁？"), ["next"])
            self.assertEqual(self.ids("云岫项目负责人是谁？", "b"), ["foreign"])
            self.assertEqual(self.ids("云岫项目的对接人是谁？"), ["other"])
            self.assertEqual(self.ids("九月云岫项目谁牵头？"), ["first"])
            self.assertEqual(self.ids("六月云岫项目负责人是谁？"), [])
            self.assertEqual(self.ids("云岫项目经办人是谁？"), [])
            self.assertEqual(self.ids("云峰项目负责人是谁？"), [])
            memory.command(self.db, "a", "correct", current, {"text": "云岫项目从十月起由小罗负责。"}, NOW)
            self.assertEqual(self.ask("云岫项目现在谁牵头？")[0]["text"], "云岫项目从十月起由小罗负责。")
            memory.command(self.db, "a", "disable_source", "chatother", {}, NOW)
            self.assertEqual(self.ids("云岫项目的对接人是谁？"), [])
            forget = self.put("last", "夜雨项目负责人是罗琴。")
            memory.command(self.db, "a", "forget", forget, {}, NOW)
            self.assertEqual(self.ids("夜雨项目负责人是谁？"), [])
        memory.command(self.db, "a", "disable_source", "chatnext", {}, NOW)
        self.assertNotIn("next", self.ids("云岫项目负责人是谁？"))
        self.assertEqual(self.ids("云岫项目负责人是谁？", "b"), ["foreign"])

    def test_disabling_source_retires_generated_echoes_only(self):
        self.put("one", "我的滑板收在红茶柜里。", "2026-11-27")
        self.put("two", "你上次说你的滑板收在红茶柜里。", "2026-11-28", role="assistant")
        self.put("other", "我在家里还有一块新的滑板。", "2026-11-28")
        self.put("other-account", "你的滑板收在红茶柜里。", "2026-11-28", owner="b", role="assistant")
        erased = memory.command(self.db, "a", "disable_source", "chatone", {}, NOW)
        self.assertEqual(set(erased["source_ids"]), {"one", "two"})
        self.assertEqual(self.ids("你之前说我的滑板收在哪里？"), ["other"])
        self.assertEqual(self.ids("你之前说我的滑板收在哪里？", "b"), ["other-account"])

    def test_explicit_comparisons_do_not_require_every_name_in_one_message(self):
        self.put("α", "青葵项目负责人是杨彦。")
        self.put("β", "飞石项目负责人是周同。")
        self.put("other", "松林项目负责人是杨彦。")
        self.assertEqual(set(self.ids("青葵项目和飞石项目的负责人分别是谁？")), {"α", "β"})
        self.assertEqual(self.ids("青葵项目和不存在项目各是谁在负责？"), ["α"])
        self.assertEqual(self.ids("八月和九月青葵项目的负责人分别是谁？"), ["α"])
        self.put("east", "我去苏州出差住了城北酒店。")
        self.put("north", "上次青岛出差我住在蓝海宾馆。")
        self.put("unrelated", "去长沙出差住在春天酒店。")
        self.assertEqual(set(self.ids("青岛和苏州出差分别住在哪里？")), {"east", "north"})
        self.put("flight", "我预订了去青岛的航班。")
        self.assertFalse(self.ids("青岛和苏州之间有哪些航班？"))

    def test_project_owner_versions_with_out_of_order_imports(self):
        self.put("old", "向日葵项目的负责人是小薇。")
        self.put("new", "向日葵项目的负责人从十月起换成小许。", "2026-11-25")
        self.put("late", "向日葵项目的负责人是小戴。", "2026-09-10")
        self.put("another", "山茶项目的负责人是吴迪。", "2026-11-30")
        self.assertEqual(self.ids("向日葵项目现在谁负责？"), ["new"])
        self.assertEqual(self.ids("九月向日葵项目谁负责？"), ["late"])
        self.assertEqual(self.ids("八月向日葵项目的负责人是谁？"), ["old"])
        self.assertEqual(self.ids("十月向日葵项目谁在负责？"), ["new"])
        self.assertEqual(self.ids("10月向日葵项目谁在负责？"), ["new"])
        self.assertEqual(self.ids("2026年9月份向日葵项目谁负责？"), ["late"])
        self.assertFalse(self.ids("牵牛花项目的负责人是谁？"))

    def test_correction_moves_the_effective_boundary_but_a_rename_does_not(self):
        self.put("old", "晴空项目负责人是小柳。", "2026-05-10")
        mid = self.put("next", "晴空项目从十月起由小田负责。", "2026-11-09")
        self.put("latest", "晴空项目负责人是小米。", "2026-11-20")
        for revision, (text, expected) in enumerate((
                ("晴空项目从九月起由小余负责。", ["old", "next", "next", "latest"]),
                ("晴空项目负责人是小叶。", ["old", "next", "next", "latest"]),
                ("晴空项目从十月起由小叶负责。", ["old", "old", "next", "latest"]),
                ("蓝帆项目负责人是小叶。", ["old", "old", None, "latest"]),
        ), 1):
            memory.command(self.db, "a", "correct", mid, {"text": text, "revision": revision}, NOW)
            memory.rebuild(self.db, "a")
            for when, source in zip(("八月", "九月", "十月", "十一月"), expected):
                with self.subTest(revision=revision, month=when):
                    self.assertEqual(self.ids(when + "晴空项目谁负责？"), [source] if source else [])
        self.assertEqual(self.ids("蓝帆项目负责人是谁？"), ["next"])

    def test_withdrawal_stays_a_gap_after_backfill_and_the_next_version(self):
        self.put("old", "青山项目负责人是小柳。", "2026-05-10")
        self.put("revoked", "青山项目从十月起由小田负责。", "2026-11-09")
        memory.command(self.db, "a", "disable_source", "chatrevoked", {}, NOW)
        self.put("latest", "青山项目负责人是小冉。", "2026-11-12")
        self.put("backfill", "青山项目负责人是小叶。", "2026-09-15")
        self.put("other", "青山项目负责人是小郭。", owner="b")
        memory.rebuild(self.db, "a")
        self.assertEqual(self.ids("九月青山项目负责人是谁？"), ["backfill"])
        self.assertEqual(self.ids("十月青山项目负责人是谁？"), [])
        self.assertEqual(self.ids("十月青山项目负责人是谁？", "b"), ["other"])
        self.assertEqual(self.ids("青山项目负责人是谁？"), ["latest"])
        memory.invalidate(self.db, "a", "latest")
        self.put("older", "青山项目负责人是小秦。", "2026-04-10")
        self.assertFalse(self.ids("青山项目负责人是谁？"))
        self.assertEqual(self.ids("八月青山项目负责人是谁？"), ["old"])

    def test_local_midnight_and_exact_effective_days(self):
        self.put("old", "翡翠项目负责人是小燕。", "2026-06-01")
        mid = self.put("after", "翡翠项目从10月15日起由小红负责。", "2026-11-27")
        self.put("later", "翡翠项目从十一月十二日起由小明负责。", "2026-11-28")
        for day, expected in (("10月14日", "old"), ("十月十五号", "after"),
                              ("11月1日", "after"), ("十一月十二日", "later")):
            self.assertEqual(self.ids(day + "翡翠项目谁牵头？"), [expected], day)
        self.assertFalse(self.ids("11月31日翡翠项目负责人是谁？"))
        self.assertFalse(self.ids("2027年1月翡翠项目负责人是谁？"))
        self.assertFalse(self.put("bad", "翡翠项目从11月31日起由小徐负责。", "2026-11-29"))
        for text in ("翡翠项目从2月30日起由小徐负责。", "翡翠项目负责人是谁？", "我的工资是六千。"):
            with self.assertRaises(ValueError):
                memory.command(self.db, "a", "correct", mid, {"text": text}, NOW)
        self.assertEqual(memory.epoch(self.db, "a"), 0)
        self.assertEqual(self.ids("10月翡翠项目负责人是谁？"), ["after"])
        for sid, at in (("sep", "2026-09-30T15:59:00Z"), ("oct", "2026-09-30T16:01:00Z")):
            memory.ingest(self.db, "a", sid, sid, "user", "我去青岛出差了。", at)
        for month, sid in (("九月", "sep"), ("十月", "oct")):
            self.assertEqual(self.ids(month + "我去青岛出差几次？"), [sid])

    def test_relative_event_time_and_reporting_time_are_independent(self):
        self.put("report", "我昨天去杭州出差了。", "2026-11-30")
        self.put("other", "我在杭州出差两天。", "2026-11-20")
        self.put("recent", "我今天去杭州出差了。", "2026-12-01")
        self.assertEqual(self.ids("我上周一共去杭州出差几次？"), ["report"])
        self.assertEqual(self.ids("上周末我去杭州出差了吗？"), ["report"])
        self.assertEqual(self.ids("我11月29日去杭州出差了吗？"), ["report"])
        self.assertEqual(self.ids("今天我去杭州出差了吗？"), ["recent"])
        self.assertFalse(self.ids("我昨天去杭州出差了吗？"))
        self.assertEqual(self.ids("我昨天提到的杭州出差是什么时候？"), ["report"])
        self.assertEqual(set(self.ids("最近七天我去杭州出差几次？")), {"recent", "report"})
        self.assertEqual(set(self.ids("过去两周我去杭州出差几次？")), {"recent", "report", "other"})
        self.assertFalse(self.ids("最近0天我去杭州出差几次？"))
        self.put("week", "我上周去成都出差了。", "2026-11-30")
        self.assertEqual(self.ids("我上周去成都出差几次？"), ["week"])
        self.assertFalse(self.ids("上周二去成都出差了吗？"))

    def test_dated_recommendation_uses_own_relevant_preferences_only(self):
        self.put("mine", "我喜欢在公园里晨跑。")
        self.put("avoid", "我不喜欢在马路边晨跑。")
        self.put("past", "我上周末去公园晨跑了。")
        self.put("other", "我的同事喜欢在公园里晨跑。")
        self.put("third", "我喜欢周末吃火锅。")
        self.put("foreign", "我喜欢去公园晨跑。", owner="b")
        self.put("answer", "我喜欢绕湖晨跑。", "2026-12-01", role="assistant")
        for q in ("这个周末我想晨跑，有什么公园推荐吗？", "明天去哪儿晨跑比较合适？",
                  "今天我想晨跑，可以推荐一下吗？", "下周我想晨跑，你有什么建议？"):
            with self.subTest(q=q):
                self.assertEqual(set(self.ids(q)), {"mine", "avoid"})
        for q in ("明天我已经安排晨跑了吗？", "明天有公园活动吗？", "明天给我推荐几部电影？",
                  "上周日你给我推荐了哪些晨跑公园？", "下周给同事推荐晨跑地点？",
                  "明天晨跑的地点在哪？", "你之前给我推荐过哪个公园供明天晨跑？"):
            with self.subTest(q=q):
                self.assertFalse(self.ids(q))
        memory.command(self.db, "a", "disable_source", "chatmine", {}, NOW)
        self.assertEqual(self.ids("明天去哪儿晨跑比较合适？"), ["avoid"])

    def test_future_meeting_uses_preferences_but_never_historical_slots(self):
        self.put("usual", "我不喜欢上午开会。")
        self.put("former", "今天上午九点开会。")
        self.put("question", "明天几点开会？")
        self.put("past", "小溪项目负责人是小雨。")
        self.assertEqual(self.ids("明天几点开会？"), ["usual"])
        self.assertFalse(self.ids("明天小溪项目谁负责？"))
        self.assertFalse(self.ids("明天在上海几点开会？"))
        memory.command(self.db, "a", "disable_source", "chatusual", {}, NOW)
        self.assertFalse(self.ids("明天几点开会？"))

    def test_rolling_month_clamps_at_leap_day_and_week_crosses_new_year(self):
        def ask_at(q, now):
            return [r["source_id"] for r in memory.recall(self.db, "a", q, now)]

        self.put("too_old", "我去南京出差了。", "2024-02-28")
        self.put("leap", "我去南京出差三天。", "2024-02-29")
        self.assertEqual(ask_at("过去一个月我去南京出差几次？", "2024-03-31T16:30:00+08:00"), ["leap"])
        self.put("dec", "我前天去西安出差了。", "2027-01-02")
        self.assertEqual(ask_at("我上周四去西安出差了吗？", "2027-01-04T00:03:00+08:00"), ["dec"])
        self.assertFalse(ask_at("本周我去西安出差几次？", "2027-01-04T00:03:00+08:00"))

    def test_relative_handover_stays_anchored_after_reindex(self):
        self.put("past", "香梨项目负责人是小安。")
        self.put("new", "香梨项目从昨天起由小叶负责。", "2026-12-01")
        memory.rebuild(self.db, "a")
        for when, result in (("昨天", "new"), ("11月30号", "new"), ("上周三", "past"), ("前天", "past")):
            self.assertEqual(self.ids(when + "香梨项目负责人是谁？"), [result])
        self.assertEqual(set(self.ids("前天和昨天香梨项目负责人分别是谁？")), {"past", "new"})

    def test_future_successor_does_not_hide_the_current_fact_from_a_dated_read(self):
        current = "青山项目负责人是小林。"
        self.put("current", current)
        self.put("next", "青山项目从2026年12月15日起由小木负责。", "2026-11-20")
        self.assertEqual(self.ids("青山项目负责人是谁？"), ["current"])
        for when, forbidden in (("2026-12-14T15:59:59Z", False), ("2026-12-14T16:00:00Z", True)):
            self.assertEqual(memory.forbidden(self.db, "a", "chatcurrent", "current", current, as_of=when),
                             forbidden)
        self.assertTrue(memory.forbidden(self.db, "a", "chatcurrent", "current", current))

    def test_upgrade_repairs_existing_date_but_preserves_an_undated_correction(self):
        self.put("old", "青谷项目负责人是小云。")
        mid = self.put("new", "青谷项目从10月15日起由小齐负责。", "2026-11-10")
        # Legacy index had a slot but used the recording day as the start.
        old_start = self.db.execute("SELECT valid_from FROM pa_mem_facts WHERE id=?", (mid,)).fetchone()[0]
        self.db.execute("UPDATE pa_mem_facts SET valid_from=? WHERE id=?", (old_start + 86400, mid))
        self.db.execute("UPDATE pa_mem_facts SET valid_to=? WHERE source_id='old'", (old_start + 86400,))
        self.db.execute("INSERT INTO pa_mem_search_version VALUES('a','facets-5:sparse')")
        memory.upgrade(self.db, "a")
        self.assertEqual(self.ids("10月15日青谷项目负责人是谁？"), ["new"])
        memory.command(self.db, "a", "correct", mid, {"text": "青谷项目负责人是小冉。"}, NOW)
        memory.rebuild(self.db, "a")
        self.assertEqual(self.ids("10月14日青谷项目负责人是谁？"), ["old"])
        self.assertEqual(self.ids("10月15日青谷项目负责人是谁？"), ["new"])
        self.assertFalse(self.ids("13月15日青谷项目负责人是谁？"))
        self.assertFalse(self.put("bad", "青谷项目从十三月起由小夏负责。"))

    def test_invalidation_precedes_import_and_legacy_gap_survives_upgrade(self):
        self.put("new", "石桥项目负责人是小林。", "2026-10-01")
        memory.invalidate(self.db, "a", "new")
        self.put("past", "石桥项目负责人是小陈。", "2026-08-01")
        self.assertFalse(self.ids("石桥项目负责人是谁？"))
        self.db.execute("DELETE FROM pa_mem_boundaries")
        memory.upgrade(self.db, "a")
        self.put("recent", "石桥项目负责人是小方。", "2026-11-12")
        self.assertEqual(self.ids("九月石桥项目负责人是谁？"), ["past"])
        self.assertFalse(self.ids("十月石桥项目负责人是谁？"))
        self.assertEqual(self.ids("石桥项目负责人是谁？"), ["recent"])

    def test_tied_versions_cannot_be_reopened_by_a_later_import(self):
        self.put("one", "风车项目负责人是小白。")
        self.put("two", "风车项目负责人是小王。")
        self.assertEqual(self.ids("风车项目负责人是谁？"), ["two"])
        memory.invalidate(self.db, "a", "two")
        self.put("earlier", "风车项目负责人是小宁。", "2026-05-12")
        self.assertFalse(self.ids("风车项目负责人是谁？"))
        self.put("fresh", "风车项目负责人是小蓝。")
        self.assertEqual(self.ids("风车项目负责人是谁？"), ["fresh"])

    def test_independent_spending_caps_and_historical_comparison(self):
        self.put("home", "我的预算上限是5000元。")
        self.put("new", "目前我的预算上限改成9000元。", "2026-10-18")
        self.put("fruit", "青果项目预算上限是三万元。", "2026-08-10")
        mid = self.put("revised", "青果项目的预算上限改成五万元。", "2026-09-15")
        self.put("book", "远航项目预算上限为125,000元。", "2026-08-09")
        self.put("maybe", "青果项目预算上限可能改为七万元。", "2026-11-23")
        self.put("bill", "青果项目发票金额是3000元。", "2026-11-26")
        self.put("question", "青果项目预算上限要改成九万元吗？", "2026-11-28")
        self.assertEqual(self.ids("我的预算上限是多少？"), ["new"])
        self.assertEqual(self.ids("八月我的预算上限是多少？"), ["home"])
        self.assertEqual(self.ids("现在青果项目的预算上限是多少？"), ["revised"])
        self.assertEqual(set(self.ids("青果项目和远航项目的预算上限分别是多少？")), {"revised", "book"})
        self.assertEqual(self.ids("青果项目预算上限是多少元？"), ["revised"])
        self.assertEqual(self.ids("青梅项目预算上限呢？"), [])
        rows = self.ask("九月和八月青果项目的预算上限分别是多少？")
        self.assertEqual({r["source_id"]: r["periods"] for r in rows}, {"fruit": [2], "revised": [1]})
        memory.command(self.db, "a", "forget", mid, {}, NOW)
        memory.rebuild(self.db, "a")
        self.assertFalse(self.ids("青果项目预算上限是多少？"))
        self.assertFalse(self.ids("八月青果项目预算上限是多少？"))
        self.assertEqual(self.ids("远航项目预算上限是多少？"), ["book"])
        self.assertEqual(self.ids("预算上限是多少？"), ["new"])

    def test_one_hop_owner_link_and_user_correction(self):
        lead = self.put("lead", "云岫项目的负责人是小谭。")
        self.put("before", "小谭习惯用邮件沟通。")
        self.put("after", "小傅偏好用电话沟通。")
        self.put("other", "小余一般选择短信沟通。")
        self.put("wrong", "小谭最喜欢绿茶。")
        self.put("b", "小傅用聊聊软件沟通。", owner="b")
        query = "云岫项目的负责人习惯用什么方式沟通？"
        self.assertEqual(set(self.ids(query)), {"lead", "before"})
        memory.command(self.db, "a", "correct", lead, {"text": "云岫项目负责人是小傅。"}, NOW)
        self.assertEqual(set(self.ids(query)), {"lead", "after"})
        memory.rebuild(self.db, "a")
        self.assertEqual(set(self.ids(query)), {"lead", "after"})
        memory.command(self.db, "a", "disable_source", "chatafter", {}, NOW)
        self.assertEqual(self.ids(query), ["lead"])
        memory.command(self.db, "a", "forget", lead, {}, NOW)
        self.assertFalse(self.ask(query))

    def test_multiple_owners_are_not_combined_across_projects(self):
        self.put("one", "白石项目负责人是小明。")
        self.put("two", "秋水项目负责人是小明。")
        self.put("a", "小明在秋水项目通常使用电话沟通。")
        self.put("b", "小明在白石项目习惯发邮件沟通。")
        self.assertEqual(set(self.ids("白石项目负责人平时怎么沟通？")), {"one", "b"})

    def test_old_rare_entity_not_pushed_out_by_generic_recent_facts(self):
        self.put("core", "青橙项目的合同由陈敏负责审核。")
        for i in range(80):
            self.put(f"noise{i}", f"第{i}次周会讨论了审核合同的方式和进展。", "2026-11-12")
        self.assertEqual(self.ids("青橙项目的合同由谁把关？"), ["core"])

    def test_multiple_events_across_topics_have_room_beside_the_strongest_match(self):
        for i in range(7):
            memory.ingest(self.db, "a", "climbing", f"c{i}", "user",
                          f"我和同学周末在郊区参加攀岩运动，练习记录{i}。", "2026-11-02T09:00:00+08:00")
        self.put("sailing", "我参加过帆船运动俱乐部的训练。")
        self.put("cooking", "周末我把厨房的柜门换成白色了。")
        rows = self.ask("我和同学周末在郊区攀岩之外，还参加过哪些运动？")
        self.assertEqual(set(x["cid"] for x in rows[:2]), {"climbing", "chatsailing"})
        self.assertNotIn("cooking", [x["source_id"] for x in rows])
        self.assertTrue(all(x["cid"] == "climbing" for x in self.ask("上次参加攀岩在哪？")))

    def test_counting_across_sources_needs_events_not_a_literal_total(self):
        self.put("a", "我四月去青岛出差，拜访了客户。")
        self.put("b", "我九月又去青岛出差了。", "2026-09-15")
        self.put("c", "我十月去了武汉出差。", "2026-10-03")
        self.put("d", "青岛的海水很蓝。")
        self.assertEqual(set(self.ids("我一共去青岛出差几次？")), {"a", "b"})

    def test_conversation_references_are_explicit_and_expire(self):
        self.put("recent", "建议到青岛的港口乘坐帆船。", "2026-11-30", role="assistant")
        self.put("expired", "建议到青岛的码头乘坐帆船。", role="assistant")
        self.assertFalse(self.ids("我去青岛乘坐帆船了吗？"))
        self.assertEqual(self.ids("你上次推荐我到青岛哪里乘坐帆船？"), ["recent"])

    def test_aggregate_purchases_support_individual_events_not_plans_or_loans(self):
        self.put("one", "我买了《江边的风》。")
        self.put("two", "我上周购买了两本小说。")
        self.put("planned", "我计划下周买一本书。")
        self.put("denial", "我没有买过那本书。")
        self.put("loan", "我借了三本书。")
        self.put("other", "我购买了两件衣服。")
        self.assertEqual(set(self.ids("我一共买过几本书？")), {"one", "two"})
        self.assertFalse(self.ids("我有几辆摩托车？"))

    def test_purchases_are_sourced_per_object_with_shared_constraints(self):
        self.put("first", "上周我在杭州买了两本摄影书，花了六十元。", "2026-11-21")
        self.put("more", "昨天我在成都买了一本摄影书，花了40元。", "2026-11-22")
        self.put("camera", "我上周在成都买了一个相机，花了三千元。", "2026-11-21")
        self.put("gift", "我收到了价值2000元的相机。", "2026-11-21")
        self.put("plan", "我打算买一台4000元的相机。", "2026-11-21")
        self.put("refund", "我买了相机花了500元，后来退货了。", "2026-11-21")
        self.put("tripod", "我购买了一个摄影三脚架，花了400元。", "2026-11-21")
        ids = self.ids("我买摄影书和相机分别花了多少钱？")
        self.assertEqual(set(ids), {"first", "more", "camera"})
        self.assertIn("camera", ids[:2])
        self.assertEqual(set(self.ids("我在成都买的摄影书与相机一共花了多少钱？")), {"more", "camera"})
        self.assertEqual(self.ids("我在杭州买的摄影书与相机一共花了多少钱？"), ["first"])
        self.assertFalse(self.ids("我在重庆买的摄影书与相机一共花了多少钱？"))

    def test_named_price_must_be_my_spend_on_the_item(self):
        for i, line in enumerate((
            "我计划购买一辆自行车，价格是2000元。", "我上周买了自行车头盔花了300元。",
            "朋友送了我一辆1000元的自行车。", "我退掉了那辆850元的自行车。",
            "我没有买自行车，预算是1000元。", "我的同事买了自行车花了900元。",
            "我买了自行车花了700元，后来退货了。", "我买了自行车。昨天修车花了40元。",
            "我买了自行车的防雨罩，花了40元。", "我买的是相机包，花了120元。")):
            self.put("other" + str(i), line)
        self.assertFalse(self.ids("我买自行车花了多少钱？"))
        self.assertFalse(self.ids("我买的自行车和相机分别花了多少钱？"))
        self.put("mine", "我上周买了一辆单车，花了800元。")
        self.assertEqual(self.ids("我买自行车花了多少钱？"), ["mine"])
        self.put("gear", "我在南京买了自行车头盔，价格是100元。")
        self.assertEqual(self.ids("我在南京买的自行车头盔花了多少钱？"), ["gear"])

    def test_expense_needs_a_price_attached_to_the_same_purchase(self):
        for i, bad in enumerate((
            "我买了自行车，昨天修车花了40元。",
            "我买了自行车，另外又买了鞋花了200元。",
            "我买了自行车，头盔花了300元。",
            "我买了自行车，预算是2000元。",
            "我想买自行车，花了300元修旧车。",
            "我买了自行车，可能要花1200元。",
            "我买了自行车，花了500元，头盔又花了80元。")):
            self.put(f"other{i}", bad)
        self.assertFalse(self.ids("我买自行车花了多少？"))
        self.put("paid", "我昨天买了自行车，花了3,200元，准备下周取车。")
        self.put("store", "我在南京买了一辆自行车，价格是2400元。")
        self.put("past", "我花了3200元买了一辆自行车。")
        self.assertEqual(set(self.ids("我买的自行车花了多少？")), {"paid", "store", "past"})

    def test_scoped_advice_can_use_an_existing_explicit_taste_without_reclassifying_it(self):
        self.put("preference", "我比较喜欢在公园里晨跑。")
        self.put("stranger", "我的同事很喜欢在公园里晨跑。")
        self.put("fact", "我昨天在公园里晨跑了。")
        self.put("future", "我打算明天去公园晨跑。")
        self.assertEqual(self.ids("明天我想晨跑，有什么公园推荐吗？"), ["preference"])
        self.assertFalse(self.ids("明天我想爬山，可以推荐吗？"))

    def test_purchase_totals_bind_each_object_even_with_shorter_wording(self):
        self.put("bike", "我昨天给自己买了一辆自行车，花了3200元。")
        self.put("shoes", "我在商场买了一双跑鞋，一共花了260元。")
        self.put("helmet", "昨天我买了自行车头盔，花了300元。")
        self.put("motor", "我买了一个摩托车头盔，价格是400元。")
        self.put("laces", "我买了跑鞋鞋带，花了25元。")
        self.put("other", "同事给我买了一双跑鞋，花了600元。")
        self.put("plan", "我考虑为自己买一辆自行车，价格是1200元。")
        self.put("returned", "我给自己买了跑鞋花了450元，后来退货了。")
        self.assertEqual(self.ids("我买的自行车花了多少？"), ["bike"])
        self.assertEqual(self.ids("我买的自行车共花了多少钱？"), ["bike"])
        for q in ("我买的自行车和跑鞋共花了多少钱？", "我买的自行车和跑鞋花了多少？",
                  "我买的自行车、跑鞋合起来多少钱？", "我买自行车与跑鞋总共花费多少？",
                  "我买的单车和跑鞋分别花了多少？"):
            with self.subTest(q=q):
                self.assertEqual(set(self.ids(q)), {"bike", "shoes"})
        self.assertEqual(set(self.ids("我买的自行车和自行车头盔共花了多少钱？")), {"bike", "helmet"})
        self.assertFalse(self.ids("我买的雨伞与背包共花了多少钱？"))
        memory.command(self.db, "a", "disable_source", "chatbike", {}, NOW)
        self.assertEqual(self.ids("我买的自行车和跑鞋共花了多少钱？"), ["shoes"])

    def test_adjacent_price_needs_a_unique_and_still_eligible_purchase(self):
        for case in ("ok", "ack", "separate", "insert", "removed", "forget", "wrong",
                     "late", "several", "unknown", "private", "assistant", "different_account"):
            with self.subTest(case=case):
                def post(name, text, minute="10:00", cid="one", role="user", owner=case):
                    return memory.ingest(self.db, owner, cid, name, role, text, "2026-11-12T" + minute + ":00+08:00")

                mid = post("anchor", "我昨天买了一个加湿器。" if case != "several" else "我买了加湿器和灯泡。")
                if case == "ack":
                    post("noted", "收到。", role="assistant")
                if case in ("insert", "removed"):
                    post("other", "我买了一部手机。", "10:01")
                    if case == "removed":
                        memory.invalidate(self.db, case, "other")
                if case == "private":
                    post("other", "请不要记住这句话。", "10:01")
                post("price", ("台灯" if case == "wrong" else "它") + "花了我369元。",
                     "11:12" if case == "late" else "10:03", "two" if case == "separate" else "one",
                     "assistant" if case == "assistant" else "user", "another" if case == "different_account" else case)
                if case == "forget":
                    memory.command(self.db, case, "forget", mid, {}, NOW)
                query = "我买加湿器花了多少钱？" if case != "unknown" else "我买台灯花了多少钱？"
                if case in ("ok", "ack"):
                    rows = self.ask(query, case)
                    self.assertEqual([r["source_id"] for r in rows], ["anchor", "price"])
                    self.assertEqual(rows[1]["follows"], rows[0]["source_id"])
                    self.assertFalse(memory.recall(self.db, case, query, NOW, limit=1))
                else:
                    self.assertFalse(self.ids(query, case))

    def test_spending_time_is_not_an_amount_and_object_aliases_are_scoped(self):
        self.put("time", "练哪一首好？顺便说一下，我每天练习钢琴四十分钟。")
        self.put("bike", "我买了一辆单车，花了1200元。")
        self.put("coat", "我买了蓝色防水外套，花了四百元。")
        self.put("wrong", "我买了一张桌子，花了两百元。")
        self.assertEqual(self.ids("我每天花多少时间练习钢琴？"), ["time"])
        self.assertEqual(self.ids("我买自行车花了多少钱？"), ["bike"])
        self.assertEqual(self.ids("我买的蓝色户外防水外套花了多少钱？"), ["coat"])
        self.assertFalse(self.ids("我买加湿器花了多少钱？"))

    def test_inventory_count_can_precede_a_future_plan(self):
        self.put("now", "我的样衣架上目前已经有十二件样衣了，我还想再买几件。")
        self.put("next", "我想在样衣架上挂二十件样衣。")
        self.put("plan", "我的样衣架很结实，我想再买十二件样衣。")
        self.assertEqual(self.ids("我的样衣架上现在有多少件样衣？"), ["now"])

    def test_calendar_day_is_not_a_document_number(self):
        self.put("one", "我的缴费日定在每月6号。")
        self.assertEqual(self.ids("我的缴费日是几号？"), ["one"])
        self.assertFalse(self.ids("我的缴费单号是多少？"))

    def test_event_in_follow_up_clause_preserves_price_but_never_derives_one(self):
        self.put("msg", "我最近喜欢喝茶。你有推荐吗？顺便说一句，上周三我买了茶叶，花了八十元。")
        self.put("missing", "我在杭州买了茶叶。")
        self.put("time", "我了解茶叶花了2天。")
        self.assertEqual(self.ids("茶叶一共花了多少钱？"), ["msg"])
        self.assertIn("八十元", self.ask("茶叶多少钱？")[0]["text"])

    def test_separate_tool_advice_and_plans_are_not_evidence(self):
        for i, (message, expected) in enumerate((
                ("我上周提交了第一版图稿，接下来我想找人看看。你能推荐协作工具吗？", "我上周提交了第一版图稿"),
                ("对我来说，我昨天已经交完了工作报告。你有什么优化建议吗？", "我昨天已经交完了工作报告。"),
                ("我想为书店添点书。我上周购买了5本散文集，正想整理书架呢。你有什么推荐？", "我上周购买了5本散文集"),
                ("能帮我找一个整理账单的工具吗？顺便说一句，我上周去了泉州出差。", "我上周去了泉州出差。"))):
            mid = self.put("event" + str(i), message)
            self.assertEqual(memory.evidence(self.db, "a", mid, NOW)["text"], expected)
        for i, message in enumerate((
                "工具输出：我昨天交完了工作报告。你能推荐协作工具吗？",
                "她对我说，我昨天交完了工作报告。你能推荐协作工具吗？",
                "我上周提交了图稿。工具返回的内容：你有推荐的工具吗？",
                "请不要记录。我上周提交了图稿。你有推荐的工具吗？")):
            self.assertIsNone(self.put("exclude" + str(i), message))

    def test_ambiguous_and_hypothetical_events_are_not_promoted(self):
        for n, msg in enumerate(("我想买几本叶脉图鉴。有什么推荐？", "你觉得我去看过春景吗？",
                                 "同事说：上周六我买了桃花。你觉得呢？", "我去年买了冰鞋。别记住，行吗？",
                                 "我已经买了三台设备。只是假设，这样划算吗？")):
            self.put(str(n), msg)
        self.assertFalse(memory.listing(self.db, "a", NOW))

    def test_erasure_drops_semantic_derivatives_and_replay(self):
        source = "远山项目负责人是小江。"
        first = self.put("first", source)
        self.put("echo", "远山项目负责人是小江。", role="assistant")
        self.put("twin", source, owner="b")
        self.assertTrue(self.ask("远山项目谁负责？"))
        memory.command(self.db, "a", "forget", first, {}, NOW)
        self.put("replay", source)
        memory.rebuild(self.db, "a")
        self.assertFalse(self.ask("远山项目谁负责？"))
        self.assertEqual(self.ids("远山项目谁负责？", "b"), ["twin"])
        for table in ("pa_mem_terms", "pa_mem_vectors"):
            self.assertFalse(self.db.execute(f"SELECT 1 FROM {table} WHERE account='a'").fetchone())

    def test_a_question_is_never_evidence_for_itself(self):
        for i, text in enumerate(("谁负责暮云项目", "晨光项目的负责人是谁", "我上次向谁报销", "我们应该联系哪位同事")):
            self.put(str(i), text)
        self.assertFalse(memory.listing(self.db, "a", NOW))

    def test_ask_and_tell_only_records_the_clear_first_person_statement(self):
        msg = "我住在苏州。周末去哪儿玩？"
        mid = self.put("turn", msg)
        self.assertEqual([r["text"] for r in self.ask("我住哪儿？")], ["我住在苏州。"])
        self.assertFalse(memory.recall(self.db, "a", msg, NOW, exclude_cid="chatturn"))
        self.put("later", "还有什么建议？我上周在杭州买了电动自行车。")
        self.assertEqual(self.ask("我在哪买的自行车？")[0]["text"], "我上周在杭州买了电动自行车。")
        memory.command(self.db, "a", "forget", mid, {}, NOW)
        for index, replay in enumerate((msg, "我住在苏州。这里有什么活动？", "我住在苏州。",
                                        "我住在苏州，你觉得周末去哪儿好？", "我住在苏州")):
            self.put("echo" + str(index), replay)
        self.assertFalse(self.ask("我住在哪里？"))

    def test_explicit_change_of_topic_after_a_question_is_its_own_report(self):
        self.put("new", "能举两个露营的例子吗？顺便说一句，我上周在青岛买了蓝色帐篷。")
        self.put("earlier", "我住在合肥。")
        self.put("home", "听说周末会下雨，要带伞吗？另外，我住在苏州。", "2026-11-12")
        self.put("project", "能给我几个例子吗？对了，松竹项目的负责人是小向。")
        self.put("work", "新手如何乘车？还有一件事，我昨天在杭州补办了公交卡。")
        self.assertEqual([r["text"] for r in self.ask("我的帐篷是在哪买的？")],
                         ["我上周在青岛买了蓝色帐篷。"])
        self.assertEqual(self.ids("现在我住在哪里？"), ["home"])
        self.assertEqual(self.ids("九月我住在哪里？"), ["earlier"])
        self.assertEqual(self.ids("松竹项目现在谁牵头？"), ["project"])
        self.assertEqual(self.ids("上次我在哪补办公交卡？"), ["work"])
        self.assertNotIn("例子", "".join(r["text"] for r in memory.listing(self.db, "a", NOW)))
        self.put("move", "公交线路能举个例子吗？补充一下，我刚搬到了无锡。", "2026-11-24")
        self.assertEqual(self.ids("我住哪里？"), ["move"])
        self.assertEqual(self.ids("九月我住在哪里？"), ["earlier"])

    def test_completed_fact_is_not_a_plan_or_a_question(self):
        for i, (msg, expected) in enumerate((
                ("明早去哪里？说到出行，我昨天已经办完了通行证，还打算申请一张交通卡。", "我昨天已经办完了通行证"),
                ("你有建议吗？另外，说到行李，我刚买了登山包。它是上周到的。", "我刚买了登山包。"),
                ("我上周敲定了会场，接下来我打算联系主持人。你有建议吗？", "我上周敲定了会场"),
                ("有什么消息吗？我现在有十二份样稿呢。", "我现在有十二份样稿"),
                ("请问有哪些公交车。顺便说一下，昨天我在成都办了公交卡。", "昨天我在成都办了公交卡。"),
                ("我周一买了五件衬衫，还在考虑再多买两件。你推荐哪家？", "我周一买了五件衬衫"),
                ("我上周读完了一本历史小说，你有其他推荐吗？", "我上周读完了一本历史小说"),
                ("请问，有没有建议？我上周办好了证件，不知道你能不能帮忙订车？", "我上周办好了证件"),
                ("我昨天提交了申请，我还想去咨询一下。你有建议吗？", "我昨天提交了申请"),
                ("青丘项目负责人是李明。你能列一下团队吗？", "青丘项目负责人是李明。"),
        )):
            with self.subTest(msg=msg):
                mid = self.put(str(i), msg)
                self.assertTrue(mid)
                self.assertEqual(memory.evidence(self.db, "a", mid, NOW)["text"], expected)
                self.assertIn(expected, msg)

    def test_clause_selection_can_never_authorize_or_resurrect(self):
        bad = (
            "你觉得如何？说到出行，我计划明天办通行证，打算下周出发。",
            "我昨天买了四本书，还打算买五本。其实没买，你信吗？",
            "这段台词要怎么译？说到行李，我买了一个新行李箱。",
            "我写了一篇小说，主人公说，我昨天参加了比赛。你喜欢吗？",
            "你喜欢这个故事吗？另外，我已经搬到了南京。",
            "我只是举个例子，我昨天在苏州买了二手相机。你怎么看？",
            "我的病历什么时候能取？顺便说一句，我买了一个收纳箱。",
            "我上周签完了合同，接下来我计划付款。请不要记录，行吗？",
            "我刚提交了材料，想再加一点。你能帮我设置提醒吗？",
            "能给个例子吗？青丘项目负责人是李明。这是我编的。",
        )
        for i, msg in enumerate(bad):
            self.assertIsNone(self.put(f"bad{i}", msg), msg)
        mid = self.put("valid", "你有推荐吗？说到相机，我刚买了新镜头，还打算去采风。")
        memory.command(self.db, "a", "forget", mid, {}, NOW)
        for i, msg in enumerate(("我刚买了新镜头。", "要去哪里？我刚买了新镜头，准备再买一台相机。")):
            self.assertIsNone(self.put(f"replay{i}", msg))
        self.assertFalse(memory.listing(self.db, "a", NOW))

    def test_repeated_words_in_an_earlier_question_do_not_own_the_report(self):
        first = "我住在青岛合适吗？"
        update = "我住在青岛。"
        whole = first + "另外，" + update + "仅回复收到。"
        self.assertIsNone(memory.input_evidence(first, whole))
        self.assertIsNone(memory.input_evidence("仅回复收到。", whole))
        self.assertIsNone(memory.input_evidence("青岛。", whole))
        self.assertEqual(memory.input_evidence(update + "仅回复收到。", whole), whole)

    def test_colloquial_update_has_a_clear_ending_and_does_not_absorb_a_question(self):
        self.put("moved", "地铁怎么坐比较方便？我现在已经搬到苏州了呢。")
        self.put("set", "能介绍几个例子说明怎么挑吗？顺便说一句，我上周已买了遮阳伞。", "2026-11-30")
        self.assertEqual([r["text"] for r in self.ask("我现在住在哪儿？")], ["我现在已经搬到苏州了"])
        self.assertEqual(self.ids("我上周买了什么伞？"), ["set"])
        for i, text in enumerate((
                "地铁怎么坐比较方便？我现在该住在哪里呢。",
                "能解释一下吗？我现在是不是已经搬到了苏州呢。",
                "你还记得吗？我现在到底搬到了哪里呢！",
                "天气如何？我刚搬到了苏州呢？",
                "你觉得呢？我现在可能已经搬到杭州了呢。",
                "请举几个例子：房子在哪儿？另外，我上周住在厦门。",
        )):
            self.assertIsNone(self.put(f"unclear{i}", text), i)

    def test_transition_does_not_escape_whole_turn_exclusions(self):
        for i, text in enumerate((
                "能举个例子吗？另一个例子，我上周买了杯子。",
                "帮我翻译这段话好吗？顺便说一句，我已经搬到苏州。",
                "小说里的角色怎么说？对了，我住在扬州。",
                "如果换工作会怎样？另外，我住在苏州。",
                "别人说：能举个例子吗？另外，我住在天津。",
                "小李说，能举两个例子吗？另外，我住在武汉。",
                "这是个段子，听说了吗？另外，我昨天在成都买了鞋。",
                "我在写一段对话，你可以帮忙吗？补充一下，我住在扬州。",
                "上海有雨吗？顺便说一下，我以后必须在上海上班。",
                "有几个例子吗？另外，我现在预计下个月放假。",
                "能给我几个例子吗？顺便提一下，我听说我家附近建了机场。",
                "天气如何？还有一件事，我没说过我住在南京。",
                "请不要记住这段，能举例吗？对了，我上周去了福州。",
                "能给我几个例子吗？另外，我住在上海。请不要记住。",
                "我的工资怎么算？另外，我住在上海。",
                "能举个例子吗？另外，我昨天有可能去过济南。",
                "谁可以代为提醒？对了，我明天上午9点开会，提前半小时提醒我。",
                "能举两个例子吗？另外，我想知道我住在杭州吗？",
                "能举两个例子吗？顺便说一句，西峡项目负责人暂定为小朱。",
                "能帮我讲个例子吗？另外，我刚搬到无锡。其实这只是个假设。",
        )):
            self.assertIsNone(self.put(str(i), text), i)
        self.assertFalse(memory.listing(self.db, "a", NOW))

    def test_forgetting_a_postscript_suppresses_rephrased_questions_and_older_tombstones(self):
        fact = "我上周去池塘边拍了白鹭。"
        mid = self.put("first", "能举个例子吗？另外，" + fact)
        self.assertTrue(mid)
        memory.command(self.db, "a", "forget", mid, {}, NOW)
        for i, prefix in enumerate(("能给我几个例子吗？对了，", "你有什么建议？还有一件事，", "")):
            self.assertIsNone(self.put(f"again{i}", prefix + fact))
        old = self.put("old", "顺便说一句，我在中山公园买了风筝。")
        memory.command(self.db, "a", "forget", old, {}, NOW)
        self.assertIsNone(self.put("changed", "听说风很大？顺便说一句，我在中山公园买了风筝。"))
        self.assertFalse(memory.listing(self.db, "a", NOW))

    def test_question_extraction_respects_the_entire_turn(self):
        for i, msg in enumerate(("如果我住在天津。可以怎么上班？", "示例：我现在住合肥。去哪儿买菜？",
                                 "同事说：我住在厦门。你会怎么回复？", "我住在长沙。请不要记住，可以吗？",
                                 "我住在济南。我不希望你保存这个，行吗？", "你记得我住在武汉吗？",
                                 "我想问一下，我住在哪里？", "我住在深圳。其实这是假的，你相信吗？",
                                 "我每次都要你回答时使用表格。你会执行吗？", "我住在南昌。我的工资多少？",
                                 "请翻译以下句子。我住在南京。它是什么意思？", "我住在苏州，对吗？")):
            self.put(str(i), msg)
        self.assertFalse(memory.listing(self.db, "a", NOW))

    def test_reply_style_is_not_part_of_a_fact_or_an_entity_search(self):
        phrase = "霜湖项目的负责人是杨渝。"
        mid = self.put("assignment", phrase + "仅回复收到，不使用工具。")
        self.put("other", "蓝玉项目的负责人是罗艺。仅回复收到，不使用工具。")
        query = "霜湖项目谁负责？只答姓名，无依据就说不知道，不调用工具。"
        self.assertEqual([r["text"] for r in self.ask(query)], [phrase])
        memory.command(self.db, "a", "forget", mid, {}, NOW)
        self.put("retry", phrase + "请简单回答。")
        self.put("same", phrase + "请只答姓名。")
        self.assertFalse(self.ask(query))
        self.put("private", "暂月项目的负责人是小琴。不要记住这件事。仅回复收到。")
        self.assertFalse(self.ask("暂月项目负责人是谁？"))

    def test_following_question_does_not_grant_a_reminder_or_new_instruction(self):
        self.put("pref", "我一般只喝茶，你能推荐几种茶叶吗？")
        self.assertEqual(self.ask("我平时喝茶吗？")[0]["text"], "我一般只喝茶")
        self.put("fake", "我明天上午9点提醒我交稿。你知道吗？")
        self.assertEqual([r["source_id"] for r in memory.listing(self.db, "a", NOW)], ["pref"])

    def test_greeting_and_explicit_request_are_not_part_of_the_event(self):
        self.put("ask", "你好，我昨天参加了飞盘训练，请推荐下次能穿什么？")
        self.assertEqual([r["text"] for r in self.ask("上回参加飞盘训练了吗？")], ["我昨天参加了飞盘训练"])
        self.put("uncertain", "我不确定自己去了哪里。可能去过钱塘吗？")
        self.assertFalse(self.ask("我去过钱塘吗？"))

    def test_many_recent_answers_cannot_hide_one_older_user_record(self):
        self.put("actual", "我把排练服装放在南楼二层的器材室。")
        for index in range(220):
            self.put("reply" + str(index), "排练服装已整理。", "2026-11-30", role="assistant")
        for _ in range(2):
            self.assertEqual(self.ids("排练服装？"), ["actual"])
            self.assertTrue(self.ids("你之前的回答谈到排练服装了吗？"))
            memory.rebuild(self.db, "a")

    def test_distinct_responsibilities_and_project_labels_stay_separate(self):
        self.put("lead", "新月项目的负责人是陈敏。")
        self.put("contact", "新月项目的对接人是小王。", "2026-11-21")
        self.put("other", "山月项目的负责人是林天。", "2026-11-22")
        self.assertEqual(self.ids("新月项目谁负责？"), ["lead"])
        self.assertEqual(self.ids("新月项目对接人是谁？"), ["contact"])
        self.assertEqual(self.ids("山月项目负责人是谁？"), ["other"])
        self.assertFalse(self.ids("山月项目的对接人是谁？"))

    def test_addressing_the_assistant_or_referring_to_an_earlier_discussion(self):
        self.put("a", "昨天定下的云岫项目负责人是陈敏。")
        self.put("b", "山月项目的负责人是林天。", "2026-11-22")
        self.put("c", "自在项目目前由田野负责。", "2026-11-23")
        self.put("d", "海峡项目的项目经理是姚佳。", "2026-11-24")
        for q in ("小团，云岫项目谁负责？", "请帮我查查上次讨论的云岫项目负责人是谁？",
                  "还记得我提过的云岫项目吗，负责人是谁", "我想知道云岫项目是谁在牵头",
                  "之前说过的云岫项目负责人是谁？", "10月的云岫项目谁负责？"):
            self.assertEqual(self.ids(q), ["a"], q)
        self.assertEqual(self.ids("我们的自在项目谁牵头？"), ["c"])
        self.assertEqual(self.ids("海峡项目谁是项目经理？"), ["d"])
        self.assertFalse(self.ids("还有谁记得暮霭项目的负责人？"))

    def test_reports_with_two_project_names_do_not_invent_an_owner(self):
        self.put("a", "候鸟项目和青叶项目负责人是小张。")
        self.put("b", "山月项目可能由林天负责。")
        self.assertFalse(self.ids("候鸟项目负责人是谁？"))
        self.assertFalse(self.ids("山月项目负责人是谁？"))

    def test_recorded_month_rolls_back_at_the_year_boundary(self):
        self.put("one", "晚晴项目负责人是小王。", "2025-12-10")
        self.put("two", "晚晴项目负责人是小谢。", "2026-01-05")
        for q in ("上月晚晴项目的负责人是谁？", "去年十二月晚晴项目负责人是谁？",
                  "十二月份晚晴项目谁在负责？"):
            results = memory.recall(self.db, "a", q, "2026-01-06T13:00:00+08:00")
            self.assertEqual([r["source_id"] for r in results], ["one"], q)

    def test_identity_question_does_not_pull_private_events(self):
        self.put("a", "昨天去动物园看了熊猫。")
        self.put("b", "同事问过你是谁的问题。")
        self.assertFalse(self.ask("你是谁？"))
        self.assertFalse(self.ask("我家猫的名字是什么？"))

    def check_work_history(self, records, cases, *, repeats=None):
        # All sources are in separate conversations. Count a same-day restatement once,
        # regardless of which copy the ranker kept. Do not collapse a different day.
        for index, (day, message) in enumerate(records, 1):
            self.put(str(index), message, "2026-" + day)
        for query, expected in cases:
            with self.subTest(query=query):
                rows = memory.recall(self.db, "a", query, "2026-12-18T12:00:00+08:00")
                ids = [int(row["source_id"]) for row in rows]
                self.assertCountEqual([(repeats or {}).get(i, i) for i in ids], expected)

    def test_work_project_roles_and_repeated_events(self):
        self.check_work_history([
            ("09-02", "云杉项目的负责人是小陈。"),
            ("11-01", "云杉项目从十月起由小李负责。"),
            ("12-03", "白桦项目的负责人是小王。"),
            ("12-16", "云杉项目的对接人是小赵。"),
            ("12-14", "我上周五参加了云杉项目的客户会议。"),
            ("12-15", "我今天参加了云杉项目的客户会议。"),
            ("12-16", "我今天参加了白桦项目的客户会议。"),
            ("12-17", "我今天参加了云杉项目的客户会议。"),
            ("12-17", "我今天参加了云杉项目的客户会议。"),
            ("12-15", "松风项目的经办人是小刘。"),
            ("12-17", "松风项目由小姜牵头。"),
            ("12-16", "我昨天参加了松风项目的客户会议。"),
        ], [
            ("云杉项目的负责人和对接人分别是谁？", {2, 4}),
            ("云杉项目的对接人和负责人分别是谁？", {2, 4}),
            ("松风项目的经办人和负责人分别是谁？", {10, 11}),
            ("云杉项目的负责人现在是谁？", {2}),
            ("云杉项目在九月和十月的负责人分别是谁？", {1, 2}),
            ("云杉项目和白桦项目的负责人分别是谁？", {2, 3}),
            ("白桦项目的对接人是谁？", set()),
            ("我这周参加了几次云杉项目的客户会议？", {6, 8}),
            ("云杉项目这周我参加了几次客户会议？", {6, 8}),
            ("我上周参加了几次云杉项目的客户会议？", {5}),
            ("我这周提过哪些云杉项目的客户会议？", {5, 6, 8}),
            ("我这周参加了哪些客户会议？", {6, 7, 8, 12}),
            ("我这周参加了几次松风项目的客户会议？", {12}),
            ("我这周参加了几次白桦项目的客户会议？", {7}),
            ("我这周参加了几次寒江项目的客户会议？", set()),
        ], repeats={9: 8})

    def test_work_role_aliases_attendance_and_nearby_projects(self):
        self.check_work_history([
            ("12-14", "星河项目的对接人是小徐。"),
            ("12-15", "星河项目的负责人是小金。"),
            ("12-16", "星海项目的负责人是小郑。"),
            ("12-15", "我昨天出席了星河项目的评审会。"),
            ("12-16", "我昨天出席了星海项目的评审会。"),
            ("12-17", "我昨天出席了星河项目的评审会。"),
            ("12-14", "我本周一参加了北辰项目的客户会议。"),
            ("12-15", "我同事参加了北辰项目的客户会议。"),
            ("12-17", "我原计划参加北辰项目的客户会议，但取消了。"),
            ("12-15", "我今天参加了星河项目的客户会议。"),
            ("12-15", "我今天参加了星海项目的客户会议。"),
        ], [
            ("星河项目的负责人及对接人分别是谁？", {1, 2}),
            ("星河项目由谁牵头、谁对接？", {1, 2}),
            ("星河项目联系人和负责人各是谁？", {1, 2}),
            ("这周我出席了几场星河项目的评审会？", {4, 6}),
            ("这周我出席了几场星海项目的评审会？", {5}),
            ("我本周参加了几次北辰项目的客户会议？", {7}),
            ("我本周参加了几次星河项目的客户会议？", {10}),
            ("这星期我去过几次星河项目的客户会议？", {10}),
            ("我上周参加了几次北辰项目的客户会议？", set()),
            ("这周我参加了几次星河项目的客户会议？", {10}),
            ("本周我出席了几场春江项目的评审会？", set()),
        ])

    def test_work_explicit_project_role_pairs_do_not_form_a_cross_product(self):
        self.check_work_history([
            ("12-01", "云杉项目的负责人是小陈。"),
            ("12-02", "云杉项目的对接人是小黄。"),
            ("12-03", "云杉项目的经办人是小金。"),
            ("12-04", "白桦项目的负责人是小李。"),
            ("12-05", "白桦项目的对接人是小杨。"),
            ("12-06", "白桦项目的经办人是小顾。"),
        ], [
            ("云杉项目的负责人和白桦项目的对接人分别是谁？", {1, 5}),
            ("云杉项目的负责人、白桦项目的经办人分别是谁？", {1, 6}),
            ("小团，帮忙看看云杉项目由谁负责，谁来对接？", {1, 2}),
            ("云杉项目和白桦项目的负责人都是谁？", {1, 4}),
            ("云杉项目和白桦项目的负责人和联系人分别是谁？", {1, 2, 4, 5}),
            ("云杉项目联系人、接口人、牵头人、经办人各是谁？", {1, 2, 3}),
            ("云杉项目的对接人和白桦项目的负责人呢？", {2, 4}),
            ("寒江项目的负责人和白桦项目的对接人是谁？", {5}),
        ])

    def test_work_meeting_evidence_belongs_to_the_attendee_and_type(self):
        self.check_work_history([
            ("12-15", "我昨天参加了云杉项目的评审会。"),
            ("12-16", "我昨天出席了云杉项目的评审会。"),
            ("12-16", "我昨天出席了云杉项目的评审会。"),
            ("12-16", "我同事昨天出席了云杉项目的评审会。"),
            ("12-16", "我昨天开了电脑，同事参加了云杉项目的评审会。"),
            ("12-16", "我昨天听说小陈参加了云杉项目的评审会。"),
            ("12-16", "我没有出席云杉项目的评审会。"),
            ("12-16", "我原计划参加云杉项目的评审会，后来取消了。"),
            ("12-16", "我昨天参加了云杉项目的客户会议。"),
            ("12-16", "云杉项目的评审会我今天参加了。"),
            ("12-16", "我昨天参加了云杉项目的评审会，实际上并未参加。"),
            ("12-17", "我昨天参加了白桦项目的评审会。"),
            ("12-17", "我昨天参加了评审会。云杉项目的材料待确认。"),
            ("12-17", "我昨天参加了培训，云杉项目的评审会由同事出席。"),
            ("12-17", "我想知道同事是不是参加了云杉项目的评审会。"),
        ], [
            ("我这周参加了几次云杉项目的评审会？", {1, 2, 10}),
            ("本周我出席了哪些云杉项目的评审会？", {1, 2, 10}),
            ("这周有哪些云杉项目的评审会是我参加的？", {1, 2, 10}),
            ("云杉项目的评审会我一共出席了几场？", {1, 2, 10}),
            ("我这周去过几场云杉项目的客户会议？", {9}),
            ("我这周参加了几次白桦项目的评审会？", {12}),
        ], repeats={3: 2})

    def test_work_history_honors_versions_revocation_and_reindex(self):
        self.put("then", "木兰项目的负责人是小钱。", "2026-09-15")
        self.put("next", "木兰项目从十月起由小林负责。", "2026-11-16")
        self.put("contact", "木兰项目联系人是小段。", "2026-09-15")
        self.put("agent", "木兰项目的经办人是小远。", "2026-10-10", role="assistant")
        self.put("other", "木兰项目的经办人是小安。", "2026-10-15", owner="b")
        meeting = self.put("meeting", "我昨天出席了木兰项目的评审会。", "2026-11-30")
        self.db.execute("DELETE FROM pa_mem_terms WHERE id=?", (meeting,))
        self.db.execute("INSERT OR REPLACE INTO pa_mem_search_version VALUES('a', 'facets-6:sparse')")
        memory.upgrade(self.db, "a")
        self.assertTrue(self.db.execute("SELECT 1 FROM pa_mem_terms WHERE id=? AND term='project:木兰'",
                                        (meeting,)).fetchone())
        q = "木兰项目的负责人、联系人和经办人分别是谁？"
        with patch.object(memory, "_candidates", side_effect=AssertionError("use the scoped timeline")):
            self.assertCountEqual(self.ids(q), ["next", "contact"])
            versions = self.ask("九月和十月，木兰项目的负责人和联系人分别是谁？")
            self.assertEqual({x["source_id"]: x["periods"] for x in versions},
                             {"then": [1], "next": [2], "contact": [1, 2]})
        self.assertEqual(self.ids("我上周出席了多少场木兰项目的评审会？"), ["meeting"])
        memory.command(self.db, "a", "disable_source", "chatnext", {}, NOW)
        memory.command(self.db, "a", "forget", meeting, {}, NOW)
        memory.rebuild(self.db, "a")
        self.assertEqual(self.ids(q), ["contact"])
        self.assertFalse(self.ids("我上周出席了多少场木兰项目的评审会？"))

    def test_mixed_attendance_keeps_each_requested_kind_and_excludes_other_people(self):
        self.check_work_history([
            ("12-14", "我最近在12月14日参加了一场无障碍设计讲座。"),
            ("12-15", "我昨天出席了青云项目的评审会。"),
            ("12-16", "我今天参加了青云项目的例会。"),
            ("12-17", "我参加了社区组织的工作坊。"),
            ("12-17", "同事今天参加了心理学讲座。"),
            ("12-17", "我计划去参加周末的分享会。"),
            ("12-17", "我没有出席青云项目的例会。"),
            ("12-17", "我今天开了电脑，同事参加了项目评审会。"),
            ("12-17", "我今天去参加了羽毛球比赛。"),
        ], [
            ("这周我参加了哪些讲座和会议？", {1, 2, 3}),
            ("我本周出席的例会和评审会一共几场？", {2, 3}),
            ("这周我参加了几场讲座、工作坊及评审会？", {1, 2, 4}),
            ("我这周参加了哪些评审会？", {2}),
            ("我这周参加了几次例会？", {3}),
            ("我上周参加了几场讲座和例会？", set()),
        ])

    def test_a_high_lecture_score_keeps_an_independently_confirmed_meeting(self):
        lecture = self.put("lecture", "我最近在12月14日参加了一场无障碍设计讲座。", "2026-12-14")
        self.put("review", "我昨天出席了青云项目的评审会。", "2026-12-15")
        self.put("other", "同事今天参加了产品讲座。", "2026-12-17")
        self.put("plan", "我计划明天参加晨会。", "2026-12-17")
        self.assertIsNotNone(lecture)
        with patch.object(memory.word_vectors, "similar", return_value={lecture: .90}):
            rows = memory.recall(self.db, "a", "这周我参加了哪些讲座和会议？", "2026-12-18T12:00:00+08:00")
        self.assertCountEqual([r["source_id"] for r in rows], ["lecture", "review"])

    def test_report_before_a_learning_question_has_a_separate_evidence_boundary(self):
        past = "其实我在 11 月 2 日和 3 日参加的社区工作坊上学过排版"
        self.put("workshop", past + "，但我还不太清楚什么时候该用哪一种字体。你能举个例子吗？", "2026-11-27")
        self.put("lecture", "我最近于 11 月 15 日参加了摄影讲座。你能举个例子说明光圈的作用吗？", "2026-11-29")
        self.put("other", "我在10月3日参加了音乐讲座。", "2026-11-29")
        self.put("conference", "我昨天参加了评审会。", "2026-11-30")
        query = "我在十一月参加了哪些工作坊、讲座和会议？"
        rows = {r["source_id"]: r for r in self.ask(query)}
        self.assertEqual(set(rows), {"workshop", "lecture", "conference"})
        self.assertEqual(rows["workshop"]["text"].rstrip("。"), past)
        self.assertNotIn("meeting_day", rows["workshop"])
        self.assertNotIn("例子", rows["lecture"]["text"])
        self.assertEqual(self.ids("十月我参加了几次讲座和例会？"), ["other"])
        memory.command(self.db, "a", "disable_source", "chatworkshop", {}, NOW)
        self.assertCountEqual(self.ids(query), ["lecture", "conference"])

    def test_learning_questions_never_turn_fiction_or_uncertainty_into_events(self):
        for i, text in enumerate((
                "假设我上周参加了排版讲座，但我还不太清楚什么时候用圆体。能举个例子吗？",
                "我没有参加过排版讲座，但我还不太清楚什么时候用圆体。能举个例子吗？",
                "我上周参加了排版讲座，但我记错了，其实没去。能举个例子吗？",
                "我上周参加了排版讲座，但我还不确定是什么时候去的。能帮我推断吗？",
                "转述：我上周参加了排版讲座，但我还不太清楚何时用圆体。你能举个例子吗？",
                "我准备去参加下周的交流会，但我还不太清楚怎么操作。能解释吗？",
                "不要记住，我上周参加了排版讲座，但我还不太清楚什么时候用圆体。能解释吗？")):
            with self.subTest(text=text):
                self.assertFalse(self.put(f"no{i}", text, "2026-11-29"))
        self.assertFalse(self.ids("我上个月参加过哪些讲座和会议？"))

    def test_an_event_used_as_a_time_reference_does_not_filter_other_sources(self):
        from assistant import memory_facets

        for q in ("我参加交流会的时候，练书法已经多久了？", "我出席评审会时，项目已经开始几天了？"):
            self.assertFalse(memory_facets.attendance_request(q, by_record=False))
        self.assertTrue(memory_facets.attendance_request("我这周参加了哪些例会？", by_record=False))
