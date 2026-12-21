"""Operator-provisioned BLE capabilities, independent of request payloads."""

import hashlib
import hmac
import json
import os
import re
from functools import lru_cache

from fastapi import HTTPException

from .ble_models import Matcher, ScanMode
from .runtime_auth import provisioned_pair


def _unique(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate consumer policy field")
    return result


@lru_cache(maxsize=1)
def _policies(raw: str) -> dict:
    try:
        entries = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return {}
    return entries if isinstance(entries, dict) else {}


def allowed(consumer_id: str, digest: str, matcher: Matcher, mode: ScanMode) -> bool:
    try:
        _, runtime_token = provisioned_pair()
    except HTTPException:
        return False
    entry = _policies(os.getenv("PIPHI_BLE_CONSUMER_TOKEN_SHA256", "{}")).get(consumer_id)
    if not isinstance(entry, dict) or entry.keys() - {"token_sha256", "device_handles", "allow_active"}:
        return False
    expected = entry.get("token_sha256")
    handles = entry.get("device_handles")
    active = entry.get("allow_active", False)
    return (
        isinstance(expected, str) and expected.isascii() and hmac.compare_digest(expected, digest)
        and not hmac.compare_digest(digest, hashlib.sha256(runtime_token.encode()).hexdigest())
        and isinstance(handles, list) and 1 <= len(handles) <= 128
        and all(isinstance(h, str) and re.fullmatch(r"ble_[0-9a-f]{32}", h) for h in handles)
        and bool(matcher.device_handles) and matcher.device_handles.issubset(handles)
        and isinstance(active, bool)
        and (mode == "passive" or (active and mode in ("active", "auto")))
    )
