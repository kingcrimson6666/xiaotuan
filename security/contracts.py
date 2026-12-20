"""Typed, canonical payloads for the simulated external action boundary."""
import hashlib
import json
import re


class SecurityError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,159}\Z")
RECIPIENT = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+\Z")
DIGEST = re.compile(r"[a-fA-F0-9]{64}\Z")


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def identifier(value, label="编号"):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise SecurityError(400, label + "无效")
    return value


def fields(body, allowed):
    if not isinstance(body, dict) or set(body) - set(allowed):
        raise SecurityError(400, "请求参数无效")


def _text(body, key, limit, multiline=False):
    value = body.get(key)
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or any((ord(char) < 32 and not (multiline and char in "\n\r\t")) or ord(char) == 127
                   or 0xD800 <= ord(char) <= 0xDFFF for char in value)):
        raise SecurityError(400, "邮件参数无效")
    return value


def _attachments(attachments):
    if not isinstance(attachments, list) or len(attachments) > 16:
        raise SecurityError(400, "附件列表无效")
    result = []
    for item in attachments:
        fields(item, ("name", "sha256"))
        name = _text(item, "name", 160)
        digest = item.get("sha256")
        if "/" in name or "\\" in name or not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise SecurityError(400, "附件版本无效")
        result.append({"name": name, "sha256": digest.lower()})
    return result


def mail_proposal(body):
    fields(body, ("recipient", "subject", "body", "attachments", "purpose", "task_id", "task_revision",
                  "replace_id", "operation_id", "connector", "task_expires_at", "source_item_id"))
    if body.get("connector", "mock_mail") != "mock_mail":
        raise SecurityError(403, "连接器未开放")
    recipient = _text(body, "recipient", 254)
    if not RECIPIENT.fullmatch(recipient):
        raise SecurityError(400, "收件地址无效")
    result = {"recipient": recipient, "subject": _text(body, "subject", 300),
              "body": _text(body, "body", 16000, multiline=True), "purpose": _text(body, "purpose", 500),
              "attachments": _attachments(body.get("attachments", []))}
    for name in ("task_id", "replace_id", "operation_id", "source_item_id"):
        if name in body:
            result[name] = identifier(body[name])
    if "task_revision" in body:
        value = body["task_revision"]
        if type(value) is not int or not 1 <= value <= 2**31 - 1:
            raise SecurityError(400, "任务版本无效")
        result["task_revision"] = value
    if "task_expires_at" in body:
        value = body["task_expires_at"]
        if type(value) not in (int, float) or not 0 < value < 2**40:
            raise SecurityError(400, "任务期限无效")
        result["task_expires_at"] = value
    return result


def page(after, limit):
    if type(after) is not int or not 0 <= after < 2**63 or type(limit) is not int or not 1 <= limit <= 100:
        raise SecurityError(400, "分页参数无效")
