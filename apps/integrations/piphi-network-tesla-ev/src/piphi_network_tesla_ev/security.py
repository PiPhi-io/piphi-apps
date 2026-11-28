from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import SecretStr

REDACTED = "[redacted]"
SENSITIVE_KEYS = {
    "access_token",
    "accesstoken",
    "account_id",
    "accountid",
    "account_subject",
    "accountsubject",
    "authorization",
    "authorization_code",
    "code",
    "code_verifier",
    "codeverifier",
    "cookie",
    "drive_state",
    "email",
    "heading",
    "headingdegrees",
    "latitude",
    "location",
    "longitude",
    "nonce",
    "refresh_token",
    "refreshtoken",
    "route",
    "speed",
    "speedmph",
    "state_token",
    "statetoken",
    "token",
    "user_id",
    "userid",
    "vin",
}
_INLINE_SECRET = re.compile(
    r"(?i)(access[_-]?token|account[_-]?(?:id|subject)|authorization|code[_-]?verifier|"
    r"cookie|latitude|longitude|refresh[_-]?token|state[_-]?token|token|user[_-]?id|vin)"
    r"([=:]\s*)([^\s,;&]+)"
)


def redact(value: Any, *, key: str | None = None, secrets: Sequence[str] = ()) -> Any:
    """Return a recursive support-safe copy, including inline secret removal."""
    known = tuple(item for item in secrets if item)
    if key and key.lower() in SENSITIVE_KEYS and value not in (None, ""):
        return REDACTED
    if isinstance(value, SecretStr):
        return REDACTED
    if isinstance(value, Mapping):
        return {
            str(item_key): redact(item, key=str(item_key), secrets=known)
            for item_key, item in value.items()
        }
    if isinstance(value, (list, tuple, set)):
        return [redact(item, secrets=known) for item in value]
    if isinstance(value, str):
        sanitized = _INLINE_SECRET.sub(r"\1\2[redacted]", value)
        for secret in known:
            sanitized = sanitized.replace(secret, REDACTED)
        return sanitized
    return value


class SecretScrubbingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = str(redact(str(record.msg)))
        if record.args:
            record.args = redact(record.args)
        return True


def install_log_scrubbing() -> None:
    scrubber = SecretScrubbingFilter()
    for logger_name in ("", "httpx", "httpcore", "uvicorn.access", "uvicorn.error"):
        logger = logging.getLogger(logger_name)
        if not any(isinstance(item, SecretScrubbingFilter) for item in logger.filters):
            logger.addFilter(scrubber)
        for handler in logger.handlers:
            if not any(isinstance(item, SecretScrubbingFilter) for item in handler.filters):
                handler.addFilter(scrubber)
