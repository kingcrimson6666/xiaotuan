"""Small, closed set of public inference failures. Never pass through provider text."""
import json
import re
import time
from .tool_protocol import strict_loads

QUOTA = "insufficient_quota"
RATE = "rate_limit_exceeded"
NOTICES = {
    QUOTA: "模型额度不足。请检查账户余额或套餐额度，恢复后再重试。",
    RATE: "模型请求过于频繁，请稍后重试。",
}
# Only the two provider rejections above can originate at the vault. Terminal
# outcomes can also include a network problem or a failure without a known cause.
UNAVAILABLE = "model_unavailable"
FAILED = "turn_failed"
INTERRUPTED = "turn_interrupted"
TURN_NOTICES = {
    **NOTICES,
    UNAVAILABLE: "模型服务暂时不可用，本次请求未完成。请稍后重试。",
    FAILED: "本次请求执行失败。重试前请先核对已执行的操作。",
    INTERRUPTED: "任务已中断，未自动重发。重试前请先核对已执行的操作。",
}
_HTTP = {QUOTA: 402, RATE: 429}
_QUOTA_CODES = frozenset({
    QUOTA, "insufficient_balance", "insufficient_credits", "insufficient_credit",
    "insufficient_funds", "balance_depleted", "account_balance_insufficient",
    "billing_hard_limit_reached", "terminal_quota_exhausted", "out_of_credits",
    "credit_balance_too_low", "arrearage", "accountoverdue", "insufficientbalance",
    "insufficientquota", "insufficientcredits", "quota_exhausted", "balance_not_enough",
})
_RATE_CODES = frozenset({RATE, "rate_limit", "rate_limit_error", "too_many_requests",
                        "requests_per_minute_exceeded", "tokens_per_minute_exceeded"})
# Some providers return a generic type with the *only* signal in error.message.
# Match the start of a short diagnostic, never a token in a normal completion.
_QUOTA_TEXT = re.compile(
    r"^(?:you exceeded your current quota|(?:your )?credit balance is too low|"
    r"(?:your )?(?:account )?(?:balance|credits?) (?:is |are )?(?:insufficient|depleted)|"
    r"insufficient (?:balance|credits?|funds|quota)|billing hard limit (?:exceeded|reached)|"
    r"out of (?:credits|funds)|you (?:have )?run out of credits)\b|"
    r"^(?:您的?|当前)?(?:账户|账号|帐户|模型|套餐|可用|API)?(?:余额不足|欠费|额度不足|额度已用完|额度已耗尽)",
    re.IGNORECASE,
)
_MAX_DIAGNOSTIC = 16384
_KNOWN_FIELDS = frozenset({
    "model", "messages", "tools", "tool_choice", "stream", "stream_options", "response_format",
    "temperature", "top_p", "frequency_penalty", "presence_penalty", "max_tokens",
    "max_completion_tokens", "stop", "reasoning_effort",
})


def _rejected_field(frame):
    """Return a fixed category only. Never log server-selected strings or subpaths."""
    error = frame.get("error") if isinstance(frame, dict) else None
    param = error.get("param") if isinstance(error, dict) else None
    if isinstance(param, str):
        field = re.split(r"[.\[]", param, maxsplit=1)[0]
        if field in _KNOWN_FIELDS:
            return field
    return "other"


class ModelRejection(Exception):
    def __init__(self, code):
        self.code = code
        self.status = _HTTP[code]
        super().__init__(NOTICES[code])

    def body(self):
        # An OpenAI-compatible envelope keeps the native Hermes client and SDK
        # on their structured billing/rate-limit paths. No upstream ids, URLs or headers.
        return json.dumps({"error": {"code": self.code, "type": self.code,
                                     "message": NOTICES[self.code]}}).encode("ascii")


def error_code(frame):
    if not isinstance(frame, dict) or frame.get("choices"):
        return None
    err = frame.get("error")
    if not isinstance(err, dict):
        return None
    values = {value.strip().lower() for key in ("type", "code")
              if isinstance(value := err.get(key), str) and len(value) <= 100}
    if values & _QUOTA_CODES:
        return QUOTA
    if values & _RATE_CODES:
        return RATE
    message = err.get("message")
    if isinstance(message, str) and _QUOTA_TEXT.match(message[:512].strip()):
        return QUOTA
    return None


def check_provider(response, *, stream):
    """Inspect bounded error envelopes only on the credential holder."""
    status = response.status
    media = response.getheader("Content-Type", "").partition(";")[0].strip().lower()
    if status not in (400, 402, 403, 429) and not (status == 200 and stream and media == "application/json"):
        return
    code = None
    field = "other"
    if (media in ("application/json", "application/problem+json") and
            response.getheader("Content-Encoding", "identity").lower() == "identity" and
            not response.getheader("Location")):
        # Do not read unbounded diagnostics or attempt to interpret an HTML denial.
        raw = bytearray()
        deadline = time.monotonic() + 5
        while len(raw) <= _MAX_DIAGNOSTIC and time.monotonic() < deadline:
            part = response.read1(_MAX_DIAGNOSTIC + 1 - len(raw))
            if not part:
                break
            raw.extend(part)
        if len(raw) <= _MAX_DIAGNOSTIC:
            try:
                frame = strict_loads(bytes(raw))
                code = error_code(frame)
                field = _rejected_field(frame)
            except ValueError:
                pass
    if code or status in (402, 429):
        raise ModelRejection(code or (QUOTA if status == 402 else RATE))
    return field


def check_relay(response):
    """Only the exact, locally generated signal can cross the model socket."""
    if response.status in (402, 429):
        reason = ModelRejection(QUOTA if response.status == 402 else RATE)
        body = reason.body()
        if response.read(len(body) + 1) == body:
            raise reason


def receipt_code(reason):
    if reason in ("billing", QUOTA):
        return QUOTA
    if reason in ("rate_limit", RATE):
        return RATE
    if reason in ("overloaded", "server_error", "timeout", "ssl_cert_verification", "connection_error"):
        return UNAVAILABLE
    return FAILED


def turn_notice(payload):
    """Use only the matching failed turn's native structure, never its text."""
    if payload.get("status") == "interrupted":
        return TURN_NOTICES[INTERRUPTED]
    if payload.get("status") not in ("failed", "error"):
        return None
    surface = payload.get("error_surface")
    if not isinstance(surface, dict):
        surface = {}
    layer, code = surface.get("layer"), surface.get("code")
    reason = payload.get("failure_reason")
    if not layer:
        outcome = receipt_code(reason)
        return TURN_NOTICES[outcome] if outcome != FAILED else None
    if layer == "billing" and code in ("billing", QUOTA):
        return NOTICES[QUOTA]
    if layer in ("provider", "endpoint", "streaming"):
        outcome = receipt_code(code)
        if outcome in (RATE, UNAVAILABLE):
            return TURN_NOTICES[outcome]
    return None
