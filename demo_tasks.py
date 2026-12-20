"""Scripted responses shared by the local Web and Android demos. No model calls."""
import time

TWO="准备明天的评审提纲，另列周末骑行清单"

def plan(text,candidates):
    if text.strip().rstrip("。")==TWO:
        return [{"action":"new","text":"准备明天的评审提纲","title":"明天的评审提纲"},
                {"action":"new","text":"另列周末骑行清单","title":"周末骑行清单"}]
    if text=="你好":
        return [{"action":"direct","text":text}]
    if "风险检查" in text:
        for c in candidates:
            if c.get("title")=="明天的评审提纲":
                return [{"action":"existing","target":c["id"],"text":text}]
    return [{"action":"new","text":text,"title":text[:16]}]

class Replies:
    def run(self,account,target,submission,text,*args,**kw):
        if "骑行" in text:
            time.sleep(1.4)
            return ("## 周末骑行清单\n\n出发前确认天气和路线，和同行人约好集合点。\n\n"
                    "### 出发前\n- 检查胎压、刹车和车灯\n- 带好头盔、手套和反光背心\n\n"
                    "### 带在身上\n- 水和易补充的能量棒\n- 备胎、撬胎棒和便携气筒\n- 手机、证件与少量现金\n\n"
                    "骑行途中记得补水，把折返点留在体力充足的时候。")
        if "风险检查" in text:
            time.sleep(0.5)
            return "已在评审最后加上**风险检查**。逐项确定风险、影响、负责人和最晚处理日期。"
        if "评审" in text:
            time.sleep(3.4)
            return ("## 明天的评审提纲\n\n先把需要大家拍板的两件事说清楚，再演示改动。\n\n"
                    "1. 目标与范围，说明这轮解决什么问题。\n2. 现场演示，走完一个真实流程。\n"
                    "3. 数据与反馈，核对结果和预期。\n4. 收尾，记下决策、责任人和跟进日期。")
        if text=="你好":return "你好，我是小团。今天有什么想一起安排的？"
        return "已记下这条补充。"+text[:60]
