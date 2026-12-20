"""Summarize a privacy-minimized pilot ledger for human review."""

import argparse
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re


MATTER_FLAGS = ("cross_session", "rescheduled_or_cancelled", "waiting")
RATINGS = {"help": {"helpful", "unhelpful"},
           "material": {"usable", "minor_changes", "not_usable"}}
OPAQUE_REF = re.compile(r"[A-Za-z0-9._-]{1,80}")
SAVED_STEPS = {"find", "organize", "follow_up"}


def _day(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("日期须使用 YYYY-MM-DD")
    return parsed


def _records(observations, start):
    seen = {}
    for row in observations:
        kind, ref = row["kind"], row["id"]
        if not OPAQUE_REF.fullmatch(ref):
            raise ValueError("试用记录需要脱敏编号")
        on = _day(row["date"])
        if on < start:
            raise ValueError("试用记录早于试用开始日")
        key = (kind, ref)
        if kind == "matter":
            domain = row["domain"]
            if domain not in ("work", "life", "study") or seen.get(key, domain) != domain:
                raise ValueError("同一事项需要一致的领域标记")
            if any(type(row.get(flag, False)) is not bool for flag in MATTER_FLAGS):
                raise ValueError("事项分类标记必须为布尔值")
            seen[key] = domain
        elif key in seen:
            raise ValueError("主动帮助、材料和事件须使用唯一编号")
        else:
            seen[key] = True

        checked = None
        if kind in RATINGS:
            rating = row.get("rating")
            if rating is not None:
                if rating not in RATINGS[kind]:
                    raise ValueError("未知的用户评价")
                checked = _day(row["rated_on"])
            elif row.get("rated_on") is not None:
                raise ValueError("存在评价日期时需要用户评价")
            if kind == "material" and rating in ("usable", "minor_changes"):
                steps = row.get("saved_steps")
                if not isinstance(steps, list) or not steps or set(steps) - SAVED_STEPS:
                    raise ValueError("确认可用的材料需要记录节省的步骤")
        elif kind == "incident":
            if row["severity"] not in ("blocking", "missed", "unwanted"):
                raise ValueError("未知的事件类型")
            if row.get("follow_up_on") is not None:
                if not OPAQUE_REF.fullmatch(row.get("follow_up_ref", "")):
                    raise ValueError("回访需要原因和处理记录的脱敏引用")
                checked = _day(row["follow_up_on"])
            elif row.get("follow_up_ref") is not None:
                raise ValueError("存在回访引用时需要回访日期")
        elif kind != "matter":
            raise ValueError("未知的试用记录类型")
        if checked is not None and checked < on:
            raise ValueError("评价或回访早于对应事件")
        yield on, checked, row


def _window(records, start, end):
    days = (end - start).days + 1
    counts = dict(help_delivered=0, rated_help=0, helpful=0, usable_materials=0)
    matter_ids = set()
    categories = {key: set() for key in (*MATTER_FLAGS, "life_or_study")}
    blocking, follow_up = [], []
    for on, checked, row in records:
        if on > end:
            continue
        kind, ref = row["kind"], row["id"]
        confirmed = checked is not None and checked <= end
        if kind == "matter":
            matter_ids.add(ref)
            for flag in MATTER_FLAGS:
                if row.get(flag):
                    categories[flag].add(ref)
            if row["domain"] in ("life", "study"):
                categories["life_or_study"].add(ref)
        elif kind == "help":
            counts["help_delivered"] += 1
            if confirmed:
                counts["rated_help"] += 1
                counts["helpful"] += row["rating"] == "helpful"
        elif kind == "material":
            counts["usable_materials"] += confirmed and row.get("rating") in ("usable", "minor_changes")
        elif row["severity"] == "blocking":
            blocking.append(ref)
        elif not confirmed:
            follow_up.append(ref)

    counts.update(matters=len(matter_ids), **{name: len(ids) for name, ids in categories.items()})
    rated, delivered = counts["rated_help"], counts["help_delivered"]
    counts["unrated_help"] = delivered - rated
    checks = dict(days=days >= 14, matters=counts["matters"] >= 10,
                  cross_session=counts["cross_session"] >= 3,
                  rescheduled_or_cancelled=counts["rescheduled_or_cancelled"] >= 2,
                  waiting=counts["waiting"] >= 2, life_or_study=counts["life_or_study"] >= 2,
                  rated_help=rated >= 5, rating_coverage=2 * rated > delivered,
                  helpful_ratio=rated > 0 and 5 * counts["helpful"] >= 4 * rated,
                  usable_materials=counts["usable_materials"] >= 3,
                  blocking_incidents=not blocking, incident_follow_up=not follow_up)
    return dict(through=end.isoformat(), days=days, counts=counts,
                rating_coverage=rated / delivered if delivered else None,
                helpful_ratio=counts["helpful"] / rated if rated else None,
                blocking_incidents=sorted(blocking), incidents_needing_follow_up=sorted(follow_up),
                pending=[name for name, passed in checks.items() if not passed])


def summarize(ledger, through):
    start = _day(ledger["start_date"])
    evidence_kind = ledger["evidence_kind"]
    if evidence_kind not in ("live", "synthetic") or through < start:
        raise ValueError("无效的证据类型或试用日期范围")
    records = list(_records(ledger["observations"], start))
    current = _window(records, start, through)
    first = _window(records, start, min(through, start + timedelta(days=13)))
    return dict(start_date=start.isoformat(), evidence_kind=evidence_kind, first_14_days=first,
                through_last_completed_day=current,
                ready_for_review=evidence_kind == "live" and not current["pending"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--through", type=date.fromisoformat, required=True,
                        help="最近一个过完的北京时间自然日")
    args = parser.parse_args()
    try:
        source = json.loads(args.ledger.read_bytes())
        shanghai_today = datetime.now(timezone(timedelta(hours=8))).date()
        if source["evidence_kind"] == "live" and args.through >= shanghai_today:
            raise ValueError("真实试用应统计到已经过完的自然日")
        print(json.dumps(summarize(source, args.through), ensure_ascii=True, indent=2))
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.error(f"试用账本无效（{type(exc).__name__}）")
