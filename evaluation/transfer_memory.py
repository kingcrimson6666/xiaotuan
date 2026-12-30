"""Fixed out-of-domain transfer set. Do not add its synonyms to the domain rules."""
import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from assistant import memory  # noqa: E402

THEN = "2026-06-12T15:00:00+08:00"
NOW = "2026-12-01T10:00:00+08:00"
CASES = (
    ("我选了山野牌的登山鞋。", "徒步需要的靴子是哪个牌子？"),
    ("我下班后经常去清风湖跑步。", "平常慢跑锻炼的地方是哪？"),
    ("老家的房屋在去年翻修过。", "乡下那栋住宅是哪年装修的？"),
    ("姐姐去年在澄江大学读研究生。", "家里谁在高校深造？"),
    ("我每周三去少年宫练钢琴。", "我何时去学乐器？"),
    ("长辈的生日礼物买了一套茶具。", "给老人祝寿送的礼品是哪种？"),
    ("我们家在城北开了一家小吃店。", "家里的餐饮生意在什么位置？"),
    ("我经常去小区旁的图书馆借小说。", "我一般到哪里借阅书籍？"),
    ("后院的玫瑰花都是外婆种的。", "家里的花园由哪位亲人栽花？"),
    ("我喜欢看历史题材的电影。", "在影视作品方面我偏爱的类型是？"),
    ("周二去街道办办理了户口迁移。", "我哪天去办的户籍变更手续？"),
    ("我们的商标注册委托给星火事务所。", "品牌标识申请找了哪家机构代理？"),
    ("上届展览请了小唐担任翻译。", "展会的口译工作由谁承担？"),
    ("修复设备需要林工带一个扳手。", "机械维修要用哪件工具？"),
    ("我的信件都送到仓库二楼。", "给我寄的邮件投递到什么位置？"),
    ("办公楼的电梯每天十点检修。", "大厦里的升降机何时维护？"),
    ("设计组由佳佳负责海报配色。", "宣传画的颜色搭配是谁管的？"),
    ("我把多余的衣服捐给了晨星公益中心。", "我的闲置服装赠送给哪个慈善机构？"),
    ("我们社团在南山开展植树活动。", "协会组织到哪里绿化造林？"),
    ("家附近的超市晚上十点关门。", "那家商场几点停止营业？"),
)
ABSENT = ("我选的帐篷什么颜色？", "哪位老师教我编程？", "钢琴花了多少钱？",
          "我邻居的宠物叫什么名字？", "我最喜欢的电视剧具体是哪一部？", "我存了几辆摩托车？",
          "哪个同事保管仓库密码？", "清风湖游泳馆的年费是多少？")


def run(model=None):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        memory.initialize(db)
        for i, (text, _) in enumerate(CASES):
            memory.ingest(db, "a", str(i), str(i), "user", text, THEN)
        ranker = None
        if model:
            from assistant.local_encoder import LocalIndex
            ranker = LocalIndex("a", model)
            while ranker.refresh(db, memory.stamp(NOW).timestamp()):
                pass
        rows = [[r["source_id"] for r in memory.recall(db, "a", q, NOW, ranker=ranker)] for _, q in CASES]
        negative = [[r["source_id"] for r in memory.recall(db, "a", q, NOW, ranker=ranker)] for q in ABSENT]
        return dict(count=len(CASES), top1=sum(r[:1] == [str(i)] for i, r in enumerate(rows)),
                    top3=sum(str(i) in r[:3] for i, r in enumerate(rows)),
                    wrong=sum(bool(r) and str(i) != r[0] for i, r in enumerate(rows)),
                    abstentions=sum(not r for r in negative), absent=len(ABSENT))


if __name__ == "__main__":
    from assistant.local_encoder import SentenceModel
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--encoder", type=Path)
    folder = parser.parse_args().encoder
    print(json.dumps(run(SentenceModel(folder) if folder else None)))
