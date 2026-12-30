"""Two weeks of synthetic work on a controlled clock, with real SQLite and no model or network."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "tests"))

from assistant_support import Fixture  # noqa: E402


def stamp(day, clock):
    return datetime.fromisoformat(f"2026-11-{day:02}T{clock}:00+08:00")


def run():
    # Expectations are specified independently of the scheduler's predicted times.
    expected = [(d, "18:00", "工作", "日报") for d in (*range(2, 7), *range(9, 14))]
    expected += [(d, "20:30", "生活", "浇花") for d in range(2, 16)]
    expected += [(d, "14:30", "评估", "开会") for d in (6, 13)]
    expected += [(2, "10:30", "采购", "快递"), (2, "10:30", "阅读", "看书"),
                 (3, "10:00", "采购", "发票"), (5, "13:30", "客户", "青川"),
                 (5, "16:15", "客户", "结论"), (6, "15:00", "等回执", "山泉"),
                 (9, "10:30", "出行", "登机牌")]
    inputs = [
        (2, "10:00", "工作", "每个工作日下午6点提醒我写日报"),
        (2, "10:00", "生活", "每天晚上8点半提醒我浇花"),
        (2, "10:00", "评估", "每周五15点开会，提前半小时提醒我"),
        (2, "10:00", "采购", "半小时后提醒我取快递"),
        (2, "10:00", "采购", "半小时后提醒我取快递"),
        (2, "10:00", "阅读", "半小时后提醒我看书"),
        (2, "10:04", "采购", "明天上午10点提醒我查发票"),
        (2, "10:05", "客户", "青川周五上午9点到11点开会，提前半小时提醒我，会后15分钟提醒我写结论"),
        (2, "10:10", "等回执", "山泉项目周五15点还没收到报价就提醒我。"),
        (2, "10:10", "等文件", "晴川项目周五15点还没收到报价就提醒我。"),
        (2, "10:12", "出行", "明天9点提醒我确认行程"),
        (2, "10:14", "整理", "帮我解释这句话的意思：「明天上午9点提醒我取书」"),
        (2, "10:15", "私人", "不记这段，明天下午3点提醒我带证件"),
        (2, "10:18", "出行", "取消确认行程的提醒"),
        (2, "10:20", "跟进", "我答应小宋周五15点交预算，提前半小时提醒我"),
        (2, "10:22", "讨论", "我没说要明天下午2点通知我出发"),
        (2, "10:24", "讨论", "明天上午10点有例会，材料还没定。"),
        (2, "10:25", "提议", "晨星项目周四上午十点有客户会议。"),
        (2, "10:26", "准备", "晨星项目的材料还没准备好。"),
        (3, "10:10", "工作", "青川那场会议改到周四下午两点。"),
        (3, "10:30", "回执", "晴川项目的报价已经收到了。"),
        (3, "11:00", "回执", "小宋已经收到预算了。"),
        (4, "10:00", "准备", "晨星项目材料已经备齐了。"),
        (9, "10:00", "出行", "半小时后通知我查登机牌"),
        (10, "10:00", "等待", "我和小方说好了，周五下午3点前交材料。"),
        (11, "10:00", "临时", "明天下午3点提醒我带合同"),
        (11, "10:01", "临时", "取消带合同的提醒"),
        (12, "10:00", "工作", "今天还有哪些待办？"),
    ]
    targets = {(stamp(day, clock), chat, word) for day, clock, chat, word in expected}
    points = {dt for dt, _, _ in targets}
    points.update(stamp(day, clock) for day, clock, _, _ in inputs)
    for day in range(2, 16):
        points.update(stamp(day, t) for t in ("08:30", "09:00", "10:00", "14:00", "14:30", "15:00",
                                              "18:00", "20:30", "23:00"))
    points.update(dt - timedelta(seconds=1) for dt, _, _ in targets)
    with closing(Fixture()) as f:
        restarts = 0
        pending_seen = pending_cleared = False
        for dt in sorted(points):
            f.set_time(dt.isoformat())
            if dt.hour == 9 and dt.minute == 0 and dt.second == 0:
                f.restart()
                restarts += 1
            for day, at, chat, text in inputs:
                if dt == stamp(day, at):
                    f.replay(f.send(chat, text))  # retransmit every request
            f.drain()
            f.drain()
            if dt in (stamp(2, "10:26"), stamp(4, "10:00")):
                cards = [r for r in f.state()["items"] if r.get("project") == "晨星" and r["status"] == "pending"]
                if dt.day == 2:
                    pending_seen = len(cards) == 1 and not cards[0]["scope"] and not cards[0]["remind_at"]
                else:
                    pending_cleared = not cards
        state = f.state()
        names = {v: k for k, v in f.children.items()}
        seen, unexpected = Counter(), []
        for delivery in state["deliveries"]:
            dt = datetime.fromisoformat(delivery["at"])
            cid = names.get(delivery["cid"])
            found = [event for event in targets if event[:2] == (dt, cid) and event[2] in delivery["text"]]
            if len(found) != 1:
                unexpected.append([dt.isoformat(), cid])
            else:
                seen[found[0]] += 1
        with f.store.tx() as db:
            posted = db.execute("SELECT count(*) FROM pa_delivery").fetchone()[0]
            sent = db.execute("SELECT count(*) FROM pa_item_sent").fetchone()[0]
        missing = sorted((dt.isoformat(), name) for dt, name, word in targets - seen.keys())
        duplicate = sum(n - 1 for n in seen.values())
        ok = (not missing and not unexpected and not duplicate and pending_seen and pending_cleared
              and not state["failed_inputs"] and not f.state("b")["deliveries"]
              and posted == sent == len(state["deliveries"]) == len(targets))
        return dict(days=14, inputs=len(inputs), checkpoints=len(points), restarts=restarts,
                    expected=len(targets), matched=len(seen), posted=posted, missing=missing,
                    unexpected=unexpected, duplicate=duplicate, pending_seen=pending_seen,
                    pending_cleared=pending_cleared, failed_inputs=state["failed_inputs"], ok=ok)


if __name__ == "__main__":
    result = run()
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0 if result["ok"] else 1)
