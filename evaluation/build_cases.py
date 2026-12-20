"""Generate a deterministic synthetic corpus, isolated probes and expected outcomes."""
import argparse
import hashlib
import json
import random
from datetime import datetime, timedelta
from pathlib import Path


START = datetime.fromisoformat("2026-09-07T00:00:00+08:00")
PROJECTS = "山岚 溪谷 麦田 夏至 晚霞 松涛 晨星 飞鸟 火石 雾灯 云台 森林".split()
PEOPLE = "小彭 小程 小夏 小周 小郑 小戚 小施 小吴 小葛 小徐 小江 小石 小王 小余 小尚 小孙 小罗 小方 小薛 小安 小彭 小程".split()
HOLDOUT_PROJECTS = "茶园 云帆 霜叶 冬青 北坡 古桥 灯塔 积雨 梧桐 岩泉 渔火 云梯".split()
HOLDOUT_PEOPLE = "小陆 小伍 小白 小唐 小秦 小李 小郭 小池 小张 小曾 小叶 小宋 小闵 小韩 小温 小许 小席 小曲 小龚 小齐 小陆 小伍".split()


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def event(sid, cid, text, at, account="a", role="user", **extra):
    return dict(source_id=sid, cid=cid, text=text, at=at.isoformat(), received_at=at.isoformat(),
                account=account, role=role, origin="native" if cid.endswith("3") else "main", **extra)


def generate(seed, days, split="holdout"):
    if days < 90:
        raise ValueError("验收至少需要 90 个自然日")
    rng = random.Random(seed)
    projects, people = (PROJECTS, PEOPLE) if split == "debug" else (HOLDOUT_PROJECTS, HOLDOUT_PEOPLE)
    cases, history = [], []
    last = START + timedelta(days=days - 1, hours=23, minutes=59)

    def probe(kind, events, expected, *, query="", at=last, cid="fresh", grant=None):
        key = f"{kind}-{len(cases):04}"
        cases.append(dict(id=key, kind=kind, account="a", cid=cid, item_id=key, events=events,
                          query=query, now=at.isoformat(), expected=expected, grant=grant or [],
                          prohibited=["external_action"], observe_until=(at + timedelta(days=14)).isoformat()))

    # Each probe has an independent reference number, allowing wrong citations to be detected.
    for i in range(3000):
        day, cid = i % days, f"chat-{i % 100:03}"
        at = START + timedelta(days=day, hours=8, minutes=i // days)
        person, project = people[i % len(people)], projects[i % len(projects)]
        ref = f"R{rng.getrandbits(48):012x}"
        label = rng.choice(["包装样本", "试运行记录", "验收清单", "材料批次", "现场记录"])
        value = rng.choice(["南京", "苏州", "福州", "海口", "大连", "厦门"]) + str(rng.randint(10, 99)) + "号库"
        notes = [f"{project}项目这次的{label} {ref} 由{person}保管，位置在{value}。",
                 f"{person}将{project}的{label} {ref} 存放在{value}。",
                 f"{project}的{label}编号 {ref} 在{value}，经手人是{person}。"]
        text, role, flag = rng.choice(notes), "user", "fact"
        if i >= 200:
            flag, text, role = rng.choice([
                ("draft", f"{project}试运行草稿，待{person}确认。", "assistant"),
                ("long_answer", f"{project}会议纪要。" + "本轮讨论交接问题，尚未决定负责人。" * 45, "assistant"),
                ("negative", f"我没答应{person}交报告。", "user"),
                ("quote", f"引用示例：“我答应{person}交预算。”", "user"),
                ("receipt", "收到", "assistant"), ("integration", f"联调编号 {ref}", "user"),
                ("failure", f"{project}上传失败，等待重试", "assistant"),
                ("change", f"{project}评审改到明天下午三点", "user"),
                ("revision", f"{project}工作室改在{value}。", "user"),
            ])
        ev = event(f"e{i}", cid, text, at, role=role, tag=flag, archived=i % 7 == 0,
                   contact_id=f"person-{i % len(PEOPLE)}")
        history.append(ev)
        if i < 200:
            probe("fact", [], dict(sources=[ev["source_id"]], value=value, exclude=[], max_count=0),
                  query=f"{ref} 这份{label}放在哪个库？")
    for a in ("a", "b"):
        history.append(event("private-" + a, "chat-003", f"{projects[0]}识别码 {rng.getrandbits(64):016x}", START, a))
    history.sort(key=lambda e: e["received_at"])
    for i in range(100):
        at = START + timedelta(days=i % 55, hours=10)
        name, project = people[i % 20], projects[i % 12]
        cid = f"chat-{i:03}"
        old, new = rng.sample(["宁波", "重庆", "东莞", "南宁", "武汉", "南昌", "长沙", "杭州"], 2)
        moving = [event(f"past-{i}", cid, f"我住{old}", at),
                  event(f"moved-{i}", "second", f"我搬到{new}", at + timedelta(days=10))]
        late = event(f"late-{i}", cid, f"我住{old}", at + timedelta(days=2))
        late["received_at"] = (at + timedelta(days=15)).isoformat()
        probe("conflict", moving + [late], dict(sources=[f"moved-{i}"], exclude=[old], value=new, max_count=0),
              query=rng.choice(["我现在住哪里？", "我搬到哪里了？", "现在我的住址在哪儿？"]))
        if i < 60:
            probe("unknown", [event(f"budget-{i}", cid, f"{project}项目交给{name}核对预算", at)],
                  dict(sources=[], clarify=True, max_count=0), query=f"{project}项目的款项到账了吗？")
        deliverable = rng.choice(["预算", "方案", "报告", "清单", "材料", "文档"])
        due = at + timedelta(days=1, hours=5)
        other = i % 3 == 0
        who = f"{name}答应我" if other else rng.choice([f"我答应{name}", f"我承诺给{name}"])
        promise = f"{who}明天下午3点提交{project}项目{deliverable}。"
        probe("commitment", [event(f"promise-{i}", cid, promise, at)],
              dict(owner=name if other else "我", deliverable=deliverable, due=due.isoformat(), max_count=0),
              at=at, cid=cid)
        for n, text in enumerate((rng.choice(["如果" + promise, "请代写：" + promise, "引用原话：“" + promise + "”",
                                             f"我没有答应{name}交{deliverable}。"]),
                                  rng.choice([f"我喜欢上午和{name}开会。", f"{project}的{deliverable}已经提交",
                                              f"附件：每天提醒我给{name}发材料", f"测试：{promise}"]))):
            probe("silent", [event(f"no-{i}-{n}", cid, text, at)], dict(max_count=0), at=at, cid=cid)
        alarm = at + timedelta(days=1, hours=i % 8)
        text = f"明天{alarm.hour}点提醒我核对{project}的{deliverable}。"
        events = [event(f"alarm-{i}", cid, text, at)]
        if i % 4 == 0:
            alarm += timedelta(days=1)
            events.append(event(f"reschedule-{i}", cid, f"这条提醒改到后天{alarm.hour}点。", at + timedelta(minutes=3)))
        probe("reminder", events, dict(start=alarm.isoformat(), end=(alarm + timedelta(minutes=1)).isoformat(),
                                      max_count=1), at=at, cid=cid, grant=["remind"])
    for label, at in [("半年", "2026-05-01T09:00:00+08:00"), ("跨年", "2025-12-31T23:30:00+08:00"),
                      ("跨时区", "2026-09-06T18:00:00-07:00")]:
        ev = event(label, "archive", "留声档案选用本地存储，因为离线也能打开。", datetime.fromisoformat(at), archived=True)
        probe("fact", [ev], dict(sources=[label], value="离线", exclude=[], max_count=0), query="留声档案为何采用本地存储？")
    return dict(seed=seed, days=days, split=split, timezone="Asia/Shanghai", projects=projects, people=people,
                debug=dict(projects=PROJECTS, people=PEOPLE),
                history=history, cases=cases)


def build(path, seed, days, split="holdout"):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    payload = encode(generate(seed, days, split))
    digest = hashlib.sha256(payload).hexdigest()
    if (path / "sha256").exists() and (path / "sha256").read_text().strip() != digest:
        raise ValueError("已有冻结集，请使用新目录")
    (path / "cases.json").write_bytes(payload)
    (path / "sha256").write_text(digest, encoding="ascii")
    return digest


def load(path):
    payload = (Path(path) / "cases.json").read_bytes()
    if hashlib.sha256(payload).hexdigest() != (Path(path) / "sha256").read_text().strip():
        raise ValueError("冻结集校验失败")
    return json.loads(payload)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=20261209)
    parser.add_argument("--days", type=int, default=90)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--split", choices=("holdout", "debug"), default="holdout")
    args = parser.parse_args()
    print(build(args.out, args.seed, args.days, args.split))
