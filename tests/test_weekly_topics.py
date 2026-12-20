import unittest
from intelligence import summarize
from weekly_report import from_journal, summarize_topics


class WeeklyTopics(unittest.TestCase):
    def test_groups_actions_and_results_without_operational_noise(self):
        record = lambda text, role, group, ref: dict(text=text, role=role, group=group, ref=ref, topic="幼苗登记", cid="c")
        items = summarize_topics([
            record("我已经完成云端联调62ab56b的幼苗编号登记。请只回复收到。","用户","用户确认完成",1),
            record("已整理幼苗清单。","助理","助理产出",2)])
        self.assertEqual(len(items),1)
        self.assertEqual(items[0]["refs"],[1,2])
        self.assertIn("幼苗编号登记",items[0]["outcome"])
        self.assertIn("清单",items[0]["outcome"])
        for token in ["回复","62ab56b","我已经","云端联调"]:
            self.assertNotIn(token,items[0]["outcome"])

    def test_proposal_and_draft_are_not_claimed_as_adopted_or_sent(self):
        items = summarize_topics([
            dict(topic="纪念章命名",cid="a",role="助理",group="助理产出",ref=1,text="推荐名字：璇玑（全称可作「璇玑星图印」）"),
            dict(topic="活动邀请文案",cid="b",role="助理",group="助理产出",ref=2,text="“诚邀您于[时间]莅临[地点]，共赴活动。”"),
            dict(topic="主会话",cid="m",role="用户",group="讨论、计划与更正",ref=3,text="你能做什么？")])
        self.assertEqual(len(items),2)
        self.assertIn("璇玑",items[0]["outcome"])
        self.assertIn("候选",items[0]["outcome"])
        self.assertIn("草稿",items[1]["outcome"])
        self.assertIn("时间",items[1]["outcome"])
        self.assertNotIn("已发送",items[1]["outcome"])

    def test_technical_ack_is_not_a_work_result(self):
        rows = [dict(topic="重启恢复验收 901d6b",cid="c",role="助理",group="助理产出",ref=1,text="验收消息已收到。")]
        self.assertEqual(summarize_topics(rows),[])


class HistoricalTopics(unittest.TestCase):
    def test_receipt_echo_is_not_an_extra_outcome_or_a_source(self):
        result = self.review(
            ("other","其他","user","你好"),
            ("other","其他","assistant","已收到：你好"),
            ("work","研发","user","等待整理"),
            ("work","研发","assistant","已收到：等待整理"),
            ("work","研发","user","我已经把预算表发给小林"),
            ("work","研发","assistant","已收到：我已经把预算表发给小林"))
        self.assertEqual(result, [("已把预算表发给小林。",["history-4"])])
        self.assertIn("报价单", self.review(("work","采购","assistant","已收到：供应商的报价单，待复核。"))[0][0])

    def review(self, *messages):
        rows, metadata = [], {}
        for i, (cid, title, role, message) in enumerate(messages):
            sid = f"history-{i}"
            at = f"2026-12-08T09:00:{i:02d}Z"
            rows.append(dict(id=sid, conversation_id=cid, role=role, text=message,
                             created_at=at, kind="history"))
            metadata[sid] = (cid, title, at, i)
        report = summarize(rows, "2026-12-08T10:00:00Z", "UTC")
        topics = from_journal(report["text"], report["sources"], metadata)
        return [(item["outcome"], [report["sources"][n-1] for n in item["refs"]])
                for item in topics]

    def test_invitation_evidence(self):
        for message, words in [
                ("缺少活动日期，请先补充日期。", ["日期"]),
                ("邀请草稿已写好，但尚未发送。", ["草稿", "尚未发送"]),
                ("邀请发送失败，正在重试。", ["发送失败", "重试"]),
                ("邀请待发送。", ["待发送"]),
                ("确认邀请已发送给客服。", ["已发送", "客服"])]:
            with self.subTest(message=message):
                (outcome, refs), = self.review(("c", "客服邀请", "assistant", message))
                for word in words:
                    self.assertIn(word, outcome)
                self.assertEqual(refs, ["history-0"])
                if "草稿" not in message:
                    self.assertNotIn("草稿", outcome)

    def test_questions_do_not_create_artifacts(self):
        for title, message in [("客户邀请", "邀请草稿写好了吗？"),
                               ("活动命名", "是否要为活动命名？")]:
            for outcome, _ in self.review(("c", title, "assistant", message)):
                self.assertIn(message, outcome)
                self.assertTrue(outcome.startswith("助理询问"))

    def test_later_completion_or_withdrawal_only_closes_matching_followup(self):
        for final in ("财务复核已完成。", "取消财务复核。"):
            messages = [("a","评审","user","我已经完成预算初稿，下周准备财务复核。"),
                        ("a","评审","assistant","等待法务签字。"),
                        ("a","评审","assistant",final),
                        ("b","评审","user","下周准备财务复核。")]
            (first, refs), (second, other_refs) = self.review(*messages)
            self.assertIn("预算初稿", first)
            self.assertIn("法务签字", first)
            self.assertIn(final[:-1], first)
            self.assertNotIn("下周", first)
            self.assertEqual(set(refs), {"history-0","history-1","history-2"})
            self.assertIn("下周", second)
            self.assertEqual(other_refs, ["history-3"])

    def test_separate_followup_survives_and_only_live_sources_are_cited(self):
        messages = [("c","评审","user","我已经完成预算初稿。"),
                    ("c","评审","user","下周准备送交财务复核。")]
        (outcome, refs), = self.review(*messages)
        self.assertIn("下周准备送交财务复核", outcome)
        self.assertEqual(set(refs), {"history-0","history-1"})
        (outcome, refs), = self.review(*messages, ("c","评审","user","我已经送交财务复核。"))
        self.assertNotIn("下周", outcome)
        self.assertEqual(set(refs), {"history-0","history-2"})

    def test_withdrawal_does_not_erase_other_fact_in_same_source(self):
        (outcome, refs), = self.review(
            ("c","场地安排","user","我已完成场地预订，下周准备餐饮复核。"),
            ("c","场地安排","user","取消餐饮复核。"))
        self.assertIn("场地预订", outcome)
        self.assertNotIn("下周", outcome)
        self.assertEqual(set(refs), {"history-0", "history-1"})

    def test_retry_and_submission_do_not_imply_review_approval(self):
        (delivery, _), (review, _) = self.review(
            ("i","客户邀请","assistant","第一次发送失败，重试后对方已收到邀请。"),
            ("r","预算安排","user","预算初稿已交给财务复核。"))
        self.assertIn("重试后对方已收到", delivery)
        self.assertIn("已交给财务复核", review)
        self.assertNotIn("通过", review)

    def test_candidate_list_and_invitation_copy_have_concise_outcomes(self):
        (names, _), (invitation, _), (casual, _) = self.review(
            ("p","播客命名","assistant","三个方向各一：\n1. **《城市底噪》**——术语\n2. **《声纹地图》**——描述\n3. **《耳朵里的城》**——描述"),
            ("i","展览邀请","assistant","“诚邀您于[时间]莅临[地点]，看海如何被画下来。”"),
            ("j","桌游邀约","assistant","就差你一个，来不来？"))
        for name in ("城市底噪","声纹地图","耳朵里的城"):
            self.assertIn(name,names)
        self.assertIn("时间和地点留待填写", invitation)
        self.assertIn("草稿", casual)
        self.assertNotIn("来不来", casual)

    def test_hypothetical_copy_is_not_a_draft(self):
        for message in ("如果只问‘来不来？’，你觉得合适吗？",
                        "诚邀您参加只是一个示例，还缺具体日期。",
                        "你是想用朋友之间那种‘周五来一局？’的语气吗？"):
            for outcome, _ in self.review(("c","客服邀请","assistant",message)):
                self.assertNotIn("草稿", outcome)

    def test_itemized_costs_survive_a_long_answer_with_a_conditional_footer(self):
        answer = ("杭州出差差旅预算（2 天 1 晚）\n一、住宿\n   中端商务酒店 450–700 元\n"
                  "二、交通\n   往返高铁约 200 元\n   市内交通 100 元\n三、合计\n"
                  "   上海出发 约 1,000 元\n如果你告诉我出发城市和住宿档次，我可以把上面的区间换成确切数字。")
        (outcome, refs), = self.review(("a","杭州出差差旅预算清单","assistant",answer))
        self.assertEqual(refs, ["history-0"])
        self.assertIn("住宿", outcome)
        self.assertIn("交通", outcome)
        self.assertNotRegex(outcome, "已报销|已支出|如果|上海出发")
        for prefix in ("预算示例：", "如果你要做预算，可以参考下面的模板：", "能否确认以下报价？"):
            for summary, _ in self.review(("a","活动预算","assistant",prefix+answer)):
                self.assertNotIn("整理了", summary)

    def test_revision_request_is_not_a_completed_action_by_the_user(self):
        (outcome, refs), = self.review(
            ("a","桌游邀请","assistant","周六开局，来不来？"),
            ("a","桌游邀请","user","把刚才的桌游邀请写短一点，保留初稿的四字代号。"))
        self.assertEqual(refs, ["history-0"])
        self.assertNotIn("把刚才", outcome)

    def test_mixed_progress_does_not_emit_negative_completion_footer(self):
        for message in ("预算初稿我整理完了，下一步是拿给财务复核。",
                        "周回顾第一版写好了，明早才发。",
                        "周回顾刚才没发出去，重试后群里已经收到了。"):
            row = dict(id="h",conversation_id="c",role="user",kind="history",
                       text=message,created_at="2026-12-08T09:00:00Z")
            journal = summarize([row],"2026-12-08T10:00:00Z","UTC")
            self.assertIn("用户确认完成", journal["text"])
            self.assertNotIn("没有找到已完成记录", journal["text"])

    def test_output_instruction_is_not_itself_a_progress_fact(self):
        (outcome, refs), = self.review(
            ("c","园艺记录","user","为准备一项独立的园艺观察记录，简短回答，只需列两点。"),
            ("c","园艺记录","user","我已经完成幼苗编号登记。请只回复收到。"))
        self.assertNotIn("列两点", outcome)
        self.assertEqual(refs, ["history-1"])

    def test_late_followup_in_long_evidence(self):
        message = ("我已经完成预算初稿。里面按部门列了今年实际支出和明年预计成本，采购费用按已收到的报价估算，"
                   "运维费用按现有合同计入，市场活动预留了场地和交通的支出，其他项目也都注明了估算依据。下一步是拿给财务复核。")
        (outcome, _), = self.review(("c","预算评审","user",message))
        self.assertIn("预算初稿", outcome)
        self.assertIn("下一步是拿给财务复核", outcome)
        self.assertNotIn("场地和交通", outcome)
        row = dict(id="budget", conversation_id="c", role="user", kind="history",
                   text=message, created_at="2026-12-08T09:00:00Z")
        journal = summarize([row], "2026-12-08T10:00:00Z", "UTC")
        self.assertEqual(journal["sources"], ["budget"])
        self.assertIn("用户确认完成", journal["text"])
        self.assertNotIn("没有找到已完成记录", journal["text"])
