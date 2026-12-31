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
        self.put("set", "能介绍几个例子说明怎么挑吗？顺便说一句，我上周已买了遮阳伞。")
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
