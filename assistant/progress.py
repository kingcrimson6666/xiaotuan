"""Read-only consolidation of explicit project updates for briefs and chat recaps."""
import re
from collections import defaultdict

# Require a single named deliverable and a complete, factual predicate. Extra
# clauses, guesses, third-party remarks and similarly named work stay separate.
_WORK = (r"(?P<project>[a-zA-Z0-9_-]{2,36}|[\u3400-\u9fff]{2,8}?)项目(?:的)?"
         r"(?P<item>技术方案|需求文档|设计方案|预算表|计划书|汇报材料|评审材料|设计稿|"
         r"方案|材料|报价单?|合同|文档|报告|预算|报表|清单|论文)")
_ACTION = (r"(?P<action>(?:已经?|刚刚?)?(?:修改(?:好|完)?(?:并|后)?)?(?:再次|重新)提交了?|"
           r"(?:已经?|刚刚?)提交了?|提交了|(?:已经?)?(?:被)?(?:退回|驳回)了?"
           r"(?:[,，](?:尚未完成|还没完成|需要修改|待修改))?|"
           r"尚未完成|还没完成|待修改|已(?:经)?完成了?|已(?:经)?通过(?:审核|审批|评审|验收))")
_SUFFIX = re.compile(r"(?:我(?:的)?|我们(?:的)?)?" + _WORK + r"[,，]?(?:我|我们)?" + _ACTION)
_PREFIX = re.compile(r"(?:我|我们)?" + _ACTION + _WORK)
_STATES = {
    "submitted": ("已有产出", "已提交"),
    "revised": ("已有产出", "已重新提交"),
    "returned": ("待办", "已退回，待修改"),
    "open": ("待办", "尚未完成"),
    "done": ("已完成", "已完成"),
    "approved": ("已完成", "已通过"),
}


def parse(text):
    if len(text) > 100 or re.search(r"可能|如果|也许|假设|听说|据说|举例|转述|例如|预计|计划将|没有|并非|不要|不是", text):
        return None
    text = text.strip(" 。！!")
    match = _PREFIX.fullmatch(text) or _SUFFIX.fullmatch(text)
    if not match or text.count("项目") != 1:
        return None
    name = match["project"]
    if name in ("这个", "那个", "这是", "其他", "另一个", "同一", "之前", "当前", "一个"):
        return None
    action = match["action"]
    if "退回" in action or "驳回" in action:
        state = "returned"
    elif "提交" in action:
        state = "revised" if "重新" in action or "再次" in action else "submitted"
    elif "通过" in action:
        state = "approved"
    elif action in ("尚未完成", "还没完成", "待修改"):
        state = "open"
    else:
        state = "done"
    return (name, match["item"]), state, action


def consolidate(updates):
    """Updates arrive in chronological order, after caller-specific visibility checks."""
    groups = defaultdict(list)
    for source, text in updates:
        parsed = parse(text)
        if parsed:
            key, state, action = parsed
            groups[key].append((source, state, action))
    for (project, item), history in groups.items():
        if len(history) < 2:
            continue
        _, current, action = history[-1]
        section, status = _STATES[current]
        if current in ("submitted", "revised"):
            if any(stage == "returned" for _, stage, _ in history[:-1]):
                status = "退回后已重新提交"
            status += "，尚未确认审核结果"
        if current == "approved":
            status = action
        yield project + "项目", item + status, section, [source for source, _, _ in history]
