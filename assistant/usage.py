"""Local budget ledger. All mutations require the caller's write transaction.

Estimates are upper bounds. Unknown outcomes keep the reservation charged
against that day, but do not hold the global execution slot indefinitely.
"""
from hashlib import sha256
from .scheduling import instant


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS pa_usage(
        account TEXT, job TEXT, day TEXT, reason TEXT, maximum INTEGER, until REAL,
        status TEXT, tokens INTEGER, cost INTEGER, PRIMARY KEY(account,job))""")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS pa_slot ON pa_usage(status) WHERE status='running'")
    db.execute("CREATE INDEX IF NOT EXISTS pa_daily ON pa_usage(account,day)")
    db.execute("CREATE TABLE IF NOT EXISTS pa_limits(account TEXT PRIMARY KEY, tokens INTEGER)")


def configure(db, account, limit):
    if type(limit) is not int or not 0 <= limit <= 10000000:
        raise ValueError("后台每日 token 上限无效")
    db.execute("INSERT OR REPLACE INTO pa_limits VALUES(?,?)", (account, limit))


def summary(db, account, now):
    at = instant(now)
    limit = db.execute("SELECT tokens FROM pa_limits WHERE account=?", (account,)).fetchone()
    rows = db.execute("""SELECT maximum,status,tokens,cost,until FROM pa_usage
                         WHERE account=? AND day=?""", (account, at.date().isoformat())).fetchall()
    result = dict(limit=limit[0] if limit else 0, requests=len(rows), tokens=0,
                  reserved=0, uncertain=0, cost_micros=0)
    for maximum, status, tokens, cost, until in rows:
        if status == "settled":
            result["tokens"] += tokens
        elif status == "running" and until > at.timestamp():
            result["reserved"] += maximum
        else:
            result["uncertain"] += maximum
        if cost is None:
            result["cost_micros"] = None
        elif result["cost_micros"] is not None:
            result["cost_micros"] += cost
    return result


def _key(job):
    if not isinstance(job, str) or not job:
        raise ValueError("后台任务编号无效")
    return sha256(job.encode()).hexdigest()


def reserve(db, account, job, reason, maximum, now):
    if reason not in ("draft", "brief", "recall") or type(maximum) is not int or maximum <= 0:
        raise ValueError("后台任务类型或额度无效")
    at = instant(now)
    db.execute("UPDATE pa_usage SET status='unknown' WHERE status='running' AND until<=?", (at.timestamp(),))
    s = summary(db, account, at)
    if s["tokens"] + s["reserved"] + s["uncertain"] + maximum > s["limit"]:
        return False
    return bool(db.execute("""INSERT OR IGNORE INTO pa_usage VALUES(?,?,?,?,?,?,'running',NULL,NULL)""",
                           (account, _key(job), at.date().isoformat(), reason, maximum, at.timestamp()+120)).rowcount)


def settle(db, account, job, tokens, cost_micros):
    if type(tokens) is not int or tokens < 0 or (cost_micros is not None and
            (type(cost_micros) is not int or cost_micros < 0)):
        raise ValueError("后台用量或费用无效")
    return bool(db.execute("""UPDATE pa_usage SET tokens=?,cost=?,status='settled'
        WHERE account=? AND job=? AND status='running'""",(tokens,cost_micros,account,_key(job))).rowcount)
