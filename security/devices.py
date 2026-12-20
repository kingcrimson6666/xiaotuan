"""Resolve a provisioned device without accepting an identity from request data."""

from dataclasses import dataclass
import hashlib
import re


IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")


def credential_digest(value):
    return hashlib.sha256(value.encode()).digest()


@dataclass(frozen=True)
class DeviceIdentity:
    account: str
    device_id: str | None = None


class DeviceCredentials:
    def __init__(self, accounts, descriptors, authority):
        self._authorizer = authority
        self._keys = {}
        if authority is None:
            if descriptors:
                raise ValueError("设备凭据需要启用安全审批")
            self._keys = {credential_digest(token): DeviceIdentity(account) for account, token in accounts.items()}
            return

        identities = set()
        for row in descriptors or ():
            account, device, token = row["account"], row["device_id"], row["token"]
            if (account not in accounts or not IDENTIFIER.fullmatch(device)
                    or not isinstance(token, str) or not 32 <= len(token) <= 512 or token in accounts.values()):
                raise ValueError("试用设备配置无效")
            identity, key = DeviceIdentity(account, device), credential_digest(token)
            if key in self._keys or identity in identities:
                raise ValueError("试用设备配置重复")
            self._keys[key] = identity
            identities.add(identity)
        if not identities:
            raise ValueError("安全试用至少需要一个独立设备凭据")
        for identity in identities:
            authority.register_device(identity.account, identity.device_id)

    def active(self, identity):
        return self._authorizer is None or self._authorizer.device_active(identity.account, identity.device_id)

    def resolve(self, token):
        if not isinstance(token, str) or not token or len(token) > 512:
            return None
        identity = self._keys.get(credential_digest(token))
        return identity if identity is not None and self.active(identity) else None
