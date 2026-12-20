"""First-stage authority rules for a single simulated connector."""
from .contracts import SecurityError

PENDING_SECONDS = 24 * 60 * 60
APPROVED_SECONDS = 10 * 60
SUBMISSION_LEASE_SECONDS = 30


def require_device(db, account, device):
    if not db.execute("SELECT 1 FROM devices WHERE account=? AND device=? AND active=1",
                      (account, device)).fetchone():
        raise SecurityError(403, "设备授权无效")


def authority(db, account):
    result = db.execute("SELECT paused, connector_enabled FROM authority WHERE account=?",
                        (account,)).fetchone()
    if result is None:
        raise SecurityError(403, "账号权限未建立")
    return result


def require_send_authority(db, account):
    status = authority(db, account)
    if status["paused"] or not status["connector_enabled"]:
        raise SecurityError(403, "外部动作已暂停或连接器已撤销")
