from __future__ import annotations

import hashlib
import hmac
import os
import re
from typing import Any

SENSITIVE_KEYS = (
    "api_key", "authorization", "credential", "password", "secret",
    "serial_port", "signature", "token",
)
# Adapter exceptions may contain credentials even when they look like identifiers.
SAFE_ERRORS = frozenset({
    "boolean_value_required", "command_queue_saturated", "empty_modbus_response",
    "finite_numeric_value_required", "invalid_coil_command_binding",
    "invalid_coil_command_quantity", "invalid_modbus_ascii_frame", "invalid_modbus_ascii_hex",
    "invalid_modbus_ascii_length", "invalid_modbus_bit_response", "invalid_modbus_byte_count",
    "invalid_modbus_crc", "invalid_modbus_lrc", "invalid_modbus_register_response",
    "invalid_point_width", "invalid_profile_raw_value", "invalid_string_encoding",
    "modbus_response_timeout", "modbus_write_confirmation_mismatch", "non_finite_point_value",
    "point_is_read_only", "point_value_above_maximum", "point_value_below_minimum",
    "point_value_encodes_invalid_raw_value", "point_value_exceeds_precision",
    "point_value_not_representable", "profile_digest_mismatch", "profile_signature_invalid",
    "serial_configuration_probe_failed", "serial_port_already_configured",
    "serial_port_not_open", "serial_port_outside_allowed_device_mount",
    "serial_reconfiguration_failed_previous_session_preserved", "string_value_required",
    "string_value_too_long", "trusted_profile_proof_required", "unexpected_modbus_function",
    "unexpected_modbus_unit", "unknown_enum_label", "unknown_enum_value", "unknown_profile_point",
    "unsupported_profile_write", "write_not_allowed", "write_outcome_unknown",
    "write_readback_mismatch", "writes_disabled",
})


def redact(value: Any, *, key: str = "", depth: int = 0) -> Any:
    if any(part in key.lower() for part in SENSITIVE_KEYS):
        return "[redacted]"
    if depth > 8:
        return "[truncated]"
    if isinstance(value, dict):
        return {str(k): redact(v, key=str(k), depth=depth + 1) for k, v in list(value.items())[:200]}
    if isinstance(value, (list, tuple)):
        return [redact(item, depth=depth + 1) for item in list(value)[:200]]
    if isinstance(value, bytes):
        return f"[binary:{len(value)}]"
    if isinstance(value, str) and len(value) > 4096:
        return value[:4096] + "[truncated]"
    return value


def safe_error_code(exc: BaseException) -> str:
    message = str(exc)
    if message in SAFE_ERRORS or re.fullmatch(r"modbus_exception_[0-9]{1,3}", message):
        return message
    for category in (TimeoutError, ConnectionError, OSError, ValueError, RuntimeError):
        if isinstance(exc, category):
            return category.__name__
    return "operation_failed"


def verify_profile_trust(*, digest: str, declared_digest: str | None, signature: str | None) -> None:
    anchor = os.getenv("PIPHI_MODBUS_PROFILE_TRUST_ANCHOR", "").strip()
    production = os.getenv("PIPHI_ENV", "").lower() == "production" or os.getenv("ENVIRONMENT", "").lower() == "production"
    if not any((anchor, declared_digest, signature)) and not production:
        return
    if not anchor or not declared_digest or not signature:
        raise ValueError("trusted_profile_proof_required")
    if not hmac.compare_digest(digest, declared_digest.lower()):
        raise ValueError("profile_digest_mismatch")
    expected = hmac.new(anchor.encode(), digest.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature.lower()):
        raise ValueError("profile_signature_invalid")
