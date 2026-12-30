"""Reproducible, synthetic single-hop retrieval examples, without any external API."""
import argparse
import json
import sqlite3
import statistics
import sys
import time
from contextlib import closing
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from assistant import memory  # noqa: E402


# Each row has one expected piece of evidence, a direct query and a paraphrase.
PROBES = [
    ("给客户的方案要先让小林过目，再对外发送。", "给客户的方案要让谁过目？", "发给甲方之前，得先找谁把关？"),
    ("上次去杭州出差，我订了湖滨的青岚酒店。", "杭州出差订的哪家酒店？", "上回去杭城，住宿选的哪儿？"),
    ("我同事陈晨负责审核差旅报销单。", "差旅报销单由谁负责审核？", "出差费用得找谁签字？"),
    ("秋季发布会的场地选了滨江艺术中心。", "秋季发布会选了哪里？", "上回新品亮相的地点定在哪儿？"),
    ("法务部的黎明负责给采购合同盖章。", "采购合同找谁盖章？", "买东西的协议用印归谁管？"),
    ("公司开票抬头是蓝桥咨询有限公司。", "公司开票抬头是什么？", "发票上应该填哪家企业名称？"),
    ("上次生产环境异常时，运维负责人老王把版本回滚了。", "生产环境异常时谁回滚了版本？", "线上故障是谁恢复了旧版？"),
    ("白鲸项目的代码放在研发组内部 GitLab。", "白鲸项目的代码放在哪？", "白鲸项目源码托管在哪里？"),
    ("我们的周报统一在星期四下午交给主管。", "周报星期几交给主管？", "每周工作小结哪天要上交？"),
    ("北京那场面试用的是腾讯会议。", "北京面试用的哪个工具？", "上次在首都远程招聘时用什么软件连线？"),
    ("新员工入职材料交给人事专员唐敏。", "入职材料交给谁？", "新人报到的资料应该找哪位 HR？"),
    ("上次来访嘉宾的停车券在前台领取。", "来访嘉宾停车券在哪里领取？", "访客免停车费的凭条去哪儿拿？"),
    ("我家猫团子平常去竹影宠物店洗澡。", "猫团子去哪里洗澡？", "给家里那只猫做清洁常去哪家？"),
    ("我的护照有效期到2028年6月。", "护照有效期到哪年？", "出国证件何时过期？"),
    ("我们租的房子每季度把房租付给张女士。", "房租付给谁？", "租金多久交一次？"),
    ("备用钥匙放在玄关最上面的抽屉里。", "备用钥匙放在哪？", "家门的另一把钥匙搁哪儿了？"),
    ("自行车在松鼠修车铺换过轮胎。", "自行车在哪里换过轮胎？", "单车上回在哪家店修的？"),
    ("我喜欢喝不加糖的拿铁。", "我喜欢喝哪种拿铁？", "点咖啡时我对甜度有什么偏好？"),
    ("我每周六在东区体育馆打羽毛球。", "每周六在哪打羽毛球？", "周末去哪里挥拍运动？"),
    ("露营装备收在地下室的灰色箱子。", "露营装备收在哪里？", "野营那套东西装在哪个盒子？"),
    ("我通常坐高铁去南京。", "去南京通常坐什么？", "我平时怎么去金陵出行？"),
    ("旅行照片都备份到了家里的 NAS。", "旅行照片备份在哪里？", "出去玩拍的相片存在哪台设备？"),
    ("书房的空调用的是格力。", "书房用什么空调？", "看书那间屋的冷气机是什么牌子的？"),
    ("上次家庭聚餐订在西湖旁的素食馆。", "家庭聚餐地点是哪里？", "上回家里人一起吃饭选的哪家餐厅？"),
]
DISTRACTORS = [
    "我上次给小林发了请假邮件。", "住宿发票要交给行政部。", "春季采购已完成。",
    "我一般把报价单交给销售审核。", "我的车位在负一层。", "去年我在北京参观了历史博物馆。",
    "部门周会上李雷提出了一个方案。", "周末经常去公园散步。", "我的行李箱是深蓝色。",
    "青山项目计划下周安排评审。", "我给家里买过一台风扇。", "上回出差在上海打车去机场。"
]
ABSENT = [
    "我的车险什么时候续保？", "雪豹项目的代码放在哪？", "上次是谁主持股东大会？", "我现在住在哪里？",
    "我给甲方的报价是多少？", "上个月客户已经付款了吗？", "我的宠物狗叫什么名字？", "上次的航班号是多少？",
    "上次出差租车的押金是多少？", "我家那台冰箱什么牌子？", "上回在成都住了哪家酒店？", "我的报销金额是多少？"
]
THEN = "2026-09-01T10:00:00+08:00"
NOW = "2026-12-01T10:00:00+08:00"


def run(count=0, repeat=1, model=None):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        memory.initialize(db)
        corpus = [f for f, _, _ in PROBES] + DISTRACTORS
        for index, fact in enumerate(corpus):
            memory.ingest(db, "owner", f"c{index}", str(index), "user", fact, THEN)
        for i in range(count):
            memory.ingest(db, "owner", "noise", f"n{i}", "user",
                          f"档案馆的项目资料第{i}卷已于上次会议后送交管理员。", NOW)
        ranker = None
        if model:
            from assistant.local_encoder import LocalIndex
            ranker = LocalIndex("owner", model)
            while ranker.refresh(db, memory.stamp(NOW).timestamp()):
                pass
        queries = {label: [(row[column], str(i)) for i, row in enumerate(PROBES)]
                   for label, column in (("direct", 1), ("paraphrase", 2))}
        queries["abstain"] = [(q, None) for q in ABSENT]
        latency = []
        output = {}
        for name, examples in queries.items():
            failed, found = [], 0
            for idx, (query, expected) in enumerate(examples):
                for _ in range(repeat):
                    start = time.perf_counter()
                    hits = [x["source_id"] for x in memory.recall(db, "owner", query, NOW, ranker=ranker)]
                    latency.append((time.perf_counter() - start) * 1000)
                if (hits[0] if hits else None) != expected:
                    failed.append([idx, hits[:3]])
                if (expected is None and not hits) or expected in hits[:3]:
                    found += 1
            output[name] = dict(total=len(examples), top1=len(examples) - len(failed), top3=found,
                                failures=failed)
        output["ms"] = dict(p50=round(statistics.median(latency), 2),
                            p95=round(sorted(latency)[int(.95 * len(latency))], 2),
                            maximum=round(max(latency), 2))
        return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--noise", type=int, default=0)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--encoder", type=Path)
    args = parser.parse_args()
    if not 0 <= args.noise <= 100000 or not 1 <= args.repeat <= 100:
        parser.error("Expected 0..100000 distractors and 1..100 runs.")
    from assistant.local_encoder import SentenceModel
    print(json.dumps(run(args.noise, args.repeat, SentenceModel(args.encoder) if args.encoder else None),
                     ensure_ascii=False))
