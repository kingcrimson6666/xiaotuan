"""Render saved recap evidence as local, topic-oriented progress notes."""
import re

from assistant import progress
from intelligence import EXCERPT_SUFFIX, _BINS, _RECENT_REVISION


_ROW = re.compile(r"^- (\d\d-\d\d \d\d:\d\d) · (用户|助理|任务状态)：(.*?) \[来源 (\d+)\](?=\n|$)", re.M | re.S)
_ACK = re.compile(r"(?:请你|请|你)?(?:只需|只要|仅需|只|仅)(?:简短)?(?:回复|回答|回一句|回)[^。！？\n]*[。！？]?")
_TRACE = re.compile(r"(?<![a-zA-Z0-9])(?=[a-fA-F0-9]{7,12}(?![a-zA-Z0-9]))(?=[a-fA-F0-9]*[a-fA-F])(?=[a-fA-F0-9]*\d)[a-fA-F0-9]{7,12}(?![a-zA-Z0-9])|(?<=(?:核验|验收|联调))\d{7,12}(?!\d)")
_CHAT = re.compile(r"^(?:你好|您好|你是谁|你能做什么|你可以做什么|收到|好的|明白|谢谢|原生会话验收|(?:.*?消息)?已收到)[啊吗呢。！!？?\s]*$")
_PLAN = r"下周|下月|明[天早晚]|接下来|后续|下一步|打算|准备|计划|预计|需要|还需|等待|等候|待|尚待|尚未|还没|未能|正在"
_PENDING = re.compile(_PLAN)
_STATE = re.compile(r"已|完成|写好|失败|成功|阻塞|未|没|缺|无法|不能|确认|取消|撤销|撤回|改期|延期|复核|请.{0,8}(?:补充|提供|告诉|确认)|[发交]了")
_UNCERTAIN = re.compile(r"[?？]|吗|是否|能否|如果|假如|若|假设|一旦|例如|比如|据说|据称|表示|提到|听说|对方说|告诉我|建议|可以|可能")
_CLOSED = re.compile(r"(?:已(?:经)?|完成|取消|撤销|作废)|(?:成功|完毕|通过|结束|好了)$")
_NEGATIVE = re.compile(r"不|未|没|失败|无法|不可|尚待|需要")
# Split independent follow-ups, keeping normal prose, questions and dependencies intact.
_FOLLOWUP = re.compile(r"[，,。；;\n]\s*(?=(?:但|且|并)?(?:" + _PLAN + r"))")
_META = re.compile(r"示例|举例|比如|假设|如果|假如|是否|能否|该不该|合适吗|样例|例如")
_SELF_DESCRIPTION = re.compile(r"(?:我是|我叫).{0,36}(?:助手|助理|模型)|我(?:能|可以)(?:帮|为)你.{0,20}(?:做|处理|回答|整理)")
_BLOCKED = re.compile(r"(?:还缺(?:少)?|缺少|缺乏|尚缺|未提供|没有提供)\s*([^，,。；;\n！？]{1,36})")


def _clean(text):
    text = _ACK.sub("", text)
    text = re.sub(r"云端联调[a-fA-F0-9]{6,12}(?![a-zA-Z0-9])的?", "", text)
    text = re.sub(r"((?:联调|验收|核验)(?:编号)?)\s*[-·:#：]?\s*[0-9a-fA-F]{6,12}(?![a-zA-Z0-9])", r"\1", text)
    return _TRACE.sub("", text).replace("**", "").replace(chr(96), "").strip(" ·，,。\n\t ")


def _artifact(title, text):
    """Recognize output in the message itself. A task title only supplies context."""
    heading = text.split("\n", 1)[0]
    if (re.search(r"预算|费用估算|报价", title + heading)
            and not _META.search(heading) and not re.search(r"模板|[?？]|无法|尚未|未能", heading)):
        # An itemized estimate is a deliverable even if a closing sentence
        # offers to refine it. Do not treat quoted alternatives as actual spend.
        priced = [line for line in text.splitlines()
                  if re.search(r"\d\s*(?:元|人民币)|[¥￥]\s*\d", line)
                  and not re.search(r"未包[含括]|不含|另计|假设|如果|例如|比如", line)]
        if len(priced) >= 2:
            labels = [label for label, pattern in (
                ("住宿", r"住宿|酒店|房费"), ("交通", r"交通|高铁|机票|往返|车费|公交"),
                ("餐饮", r"餐饮|餐费|伙食"), ("场地", r"场地|场租"), ("物料", r"物料|材料费")
            ) if any(re.search(pattern, line) for line in priced)]
            return "整理了" + ("、".join(labels) + "等" if labels else "") + "分项费用估算"
    if re.search(r"命名|取名|节目名|起名|名字|名称", title) or text.startswith(("推荐名字", "推荐名称")):
        proposed = re.match(r"(?:推荐(?:的)?(?:名[字称])?|(?:候选|备选)名称|名字|命名)(?:为|是|叫|[:：])\s*[「《“]?([^（）()。\n，,」》”？?]{1,24})", text)
        if proposed and not _UNCERTAIN.search(proposed[0]):
            return "提出候选名「" + proposed[1].strip() + "」"
        options = re.findall(r"(?:^|\n)\s*(?:[-*•]|\d+[.)、．])\s*[「《“]([^」》”\n]{1,24})[」》”]", text)
        if options and not _META.search(text.split("\n", 1)[0]):
            return "提出候选名" + "、".join("「" + n + "」" for n in dict.fromkeys(options[:4]))
    if re.search(r"邀请|邀约|请柬", title):
        # A quoted or directly addressed invitation is an actual piece of copy.
        copy = re.match(r"^[“「\"]?((?:诚邀|敬邀|诚挚邀请|诚挚地邀请|恭请)\s*(?:您|你|各位|大家)[^。！？\n]*|[^。！？“「‘《\x22\x27\n]{0,60}(?:来不来|来一局|一起来吗)[？?][”」\x22]?(?=$|\s))", text)
        if copy and not (_META.search(copy[0]) or _BLOCKED.search(copy[0]) or re.search(r"请问|无法", copy[0])):
            fields = [f for f in ("时间", "地点") if re.search(r"[\[【（(]" + f + r"[\]】）)]", copy[0])]
            return "起草了邀请草稿" + ("，" + "和".join(fields) + "留待填写" if fields else "")
    return None


def _action_key(clause):
    # Compare the named action after removing tense and disposition. Keep action
    # verbs and participants, e.g. sending for review differs from finishing review.
    key = re.sub(r"^(?:但|且|并|我(?:们)?|已经|下周|下月|明天|后续|下一步|接下来|打算|计划|准备|还需|需要|正在|尚待|等待|等候|待|取消|撤销|作废|完成|已)+", "", clause)
    key = re.sub(r"已经|已|了$", "", key)
    key = re.sub(r"(?:完成|完毕|取消|撤销|成功|通过|结束)$", "", key)
    return key.strip(" ：:")


def _facts(row, title, text):
    if row["role"] == "用户" and _RECENT_REVISION.match(text) and not re.search(
            r"已经|完成|改好|写好|改完|写完|改了|写了|已发|已交", text):
        return
    if row["role"] == "助理":
        if _SELF_DESCRIPTION.search(text) or re.search(r"通用模板|(?:仅为|只是|仅供).{0,5}(?:模板|示范)", text):
            return
        artifact = _artifact(title, text)
        if artifact:
            yield artifact, None, None
            # Keep independently stated delivery status after a quoted artifact.
            status = re.search(r"[。！？?！）)」”\n][\s，,。]*([^。！？\n]*(?:发送|发出|收到|投递|寄出)[^。！？\n]*)", text)
            if status:
                yield status[1], None, None
            return
        missing = _BLOCKED.search(text)
        if missing and not re.search(r"如果|假如|若|例如|比如", text[:missing.start()]):
            yield "待补充" + missing[1], None, None
            return
    if row["role"] == "用户" and re.search(r"简短回答|(?:只需|只要|只用|仅需)(?:列|答|写|说|给)", text):
        # Preserve completed statements if a presentation instruction follows them.
        first = re.split(r"[。；;]", text, maxsplit=1)[0]
        if first != text and row["group"] == _BINS[0]:
            yield from _facts(row, title, first)
        return
    # Journal group is a hint; historical result rows can contain just a question.
    if not (_STATE.search(text) or _PENDING.search(text) or row["group"] in (_BINS[0], _BINS[2])):
        return
    if len(text) > 85:
        # A narrative often puts next actions at the end. Select complete short
        # statements, and keep quoted or hypothetical examples out of results.
        if not re.search(r"如果|假如|比如|示例|例如|[「“]", text):
            for sentence in re.split(r"[。；;\n]", text):
                sentence = sentence.strip()
                if 0 < len(sentence) <= 85 and (
                    re.match(r"^(?:(?:我|我们)?已|下一步|接下来|还需|下周|后续|明[天早晚])", sentence)
                    or re.search(r"失败|尚未|待补|(?:整理|写)(?:好|完)了", sentence)
                ):
                    yield from _facts(row, title, sentence)
        return
    if _UNCERTAIN.search(text):
        yield ("助理询问：" if row["role"] == "助理" and text.endswith(("?", "？")) else "") + text, None, None
        return
    for clause in _FOLLOWUP.split(text):
        clause = clause.strip(" 。；;\r\n")
        if not clause:
            continue
        clause = re.sub(r"^我(?:已经|已)", "已", clause)
        pending = _PENDING.search(clause)
        closed = _CLOSED.search(clause) and not (pending or _NEGATIVE.search(clause))
        key = _action_key(clause)
        yield clause, key if pending else None, key if closed else None


def summarize_topics(records):
    topics = {}
    inputs = set()
    ordered = sorted(records, key=lambda r: r.get("order", ("", r["ref"])))
    merged = {}
    handled = set()
    for project, summary, _, refs in progress.consolidate(
            (r["ref"], r["text"]) for r in ordered if r["role"] == "用户"):
        merged[refs[-1]] = project, summary, refs
        handled.update(refs)
    for row in ordered:
        text = _clean(row["text"])
        if row["role"] == "用户":
            inputs.add((row.get("cid"), text))
            if row["ref"] in handled:
                if row["ref"] in merged:
                    project, summary, refs = merged[row["ref"]]
                    entries = topics.setdefault((("project", project), project), [])
                    entries.extend((summary, ref, None) for ref in refs)
                continue
        elif row["role"] == "助理":
            echo = re.fullmatch(r"(?:已收到|收到)[：:]\s*(.*)",text,re.S)
            if echo and (_CHAT.fullmatch(echo[1]) or (row.get("cid"),echo[1]) in inputs):
                continue
        if not text or _CHAT.fullmatch(text) or re.fullmatch(r"(?:等待|正在)(?:整理|处理|生成|思考)中?[.。…]*",text):
            continue
        title = _clean(row["topic"] or "")
        if (not title or title == "主会话") and row["group"] not in (_BINS[0], _BINS[1]):
            continue
        facts = list(_facts(row, title, text))
        if not facts:
            continue
        if not title or title == "主会话":
            title = re.sub(r"^(?:我已经|我已|已|确认完成|完成|讨论|准备|计划)+", "", facts[0][0])[:26]
        key = (row.get("cid") or row["ref"], title)
        entries = topics.setdefault(key, [])
        for fact, pending, closed in facts:
            if closed:
                entries[:] = [e for e in entries if e[2] != closed]
            entries.append((fact, row["ref"], pending))
    items = []
    for (_, title), entries in topics.items():
        facts = dict.fromkeys(e[0] for e in entries)
        refs = list(dict.fromkeys(e[1] for e in entries))
        outcome = "；".join(facts)
        if not outcome.endswith(("？", "?", "！", "!", "。")):
            outcome += "。"
        items.append(dict(title=title, outcome=outcome, refs=refs))
    return sorted(items, key=lambda item: bool(re.search(r"核验|验收|联调", item["title"])))


def display_journal(journal):
    """Recheck an old negative footer without rewriting its evidence or numbering."""
    footer = "\n\n这段时间的会话里没有找到已完成记录。"
    if journal.endswith(footer):
        from intelligence import _category
        roles = {"用户":"user","助理":"assistant","任务状态":"system"}
        for match in _ROW.finditer(journal):
            _, actor, text, _ = match.groups()
            if _category({"role": roles[actor], "text": text}) in (0, 1):
                return journal[:-len(footer)]
    return journal


def from_journal(journal, sources, metadata):
    """Bind facts to the original report's source numbers and original evidence."""
    if not journal.startswith("会话回顾 · "):
        return None
    records = []
    offset = 0
    group = None
    start_month_day = journal[len("会话回顾 · ")+5:len("会话回顾 · ")+10]
    for match in _ROW.finditer(journal):
        for line in journal[offset:match.start()].splitlines():
            if line in _BINS:
                group = line
        minute, role, text, n = match.groups()
        ref = int(n)
        if not group or ref != len(records)+1 or ref > len(sources):
            return None
        cid, title, *details = metadata.get(sources[ref-1], (None, None))
        order = details[:2]
        full_text = details[2] if len(details) > 2 else None
        if text.endswith(EXCERPT_SUFFIX) and full_text:
            prefix = text.removesuffix(EXCERPT_SUFFIX)
            if full_text.strip().startswith(prefix):
                text = full_text.strip()
        # For older callers without timestamps use the displayed local minute.
        fallback = (str(int(minute[:5] < start_month_day)) + minute, ref)
        records.append(dict(ref=ref, text=text, role=role, group=group, cid=cid,
                            topic=title, order=tuple(order) if order else fallback))
        offset = match.end()
    return summarize_topics(records) if len(records)==len(sources) else None
