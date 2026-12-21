"""Container authority is provisioned at launch, never learned from traffic."""
from __future__ import annotations

import json
import os
from collections.abc import Iterable

from .settings import INTEGRATION_ID
from .state import runtime


def _header_value(value: str) -> bool:
    return bool(value) and all("!" <= char <= "~" and char != "," for char in value)


def container_credentials() -> tuple[str, str] | None:
    owner = os.getenv("PIPHI_CONTAINER_ID", "")
    token = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "")
    if not _header_value(owner) or not _header_value(token):
        return None
    if runtime.auth.container_id not in ("", owner) or runtime.auth.internal_token not in ("", token):
        return None
    return owner, token


def matches_scope(fields: Iterable[tuple[str, object]], owner: str) -> bool:
    integration = os.getenv("PIPHI_INTEGRATION_ID") or INTEGRATION_ID
    for key, value in fields:
        if key in ("container_id", "containerId") and value != owner:
            return False
        if key in ("integration_id", "integrationId") and value not in (None, integration):
            return False
        if key in ("internal_token", "internalToken") and value is not None:
            return False
    return True


def decode_scoped_json(body: bytes | str, owner: str, *, row_id: str | None = None) -> object:
    # Inspect every object before JSON/Pydantic discard duplicate keys,
    # alternative spellings or extra fields in targets and snapshot items.
    def check_members(pairs: list[tuple[str, object]]) -> dict[str, object]:
        if not matches_scope(pairs, owner):
            raise ValueError
        fields = dict(pairs)
        if row_id is not None:
            # A stored schedule represents one configuration, unlike a sync request.
            if len(fields) != len(pairs):
                raise ValueError
            for key in ("config_id", "configId"):
                if fields.get(key) not in (None, row_id):
                    raise ValueError
        return fields

    return json.loads(body, object_pairs_hook=check_members)


def body_matches_scope(body: bytes, owner: str) -> bool:
    try:
        decode_scoped_json(body, owner)
    except (ValueError, RecursionError):
        return False
    return True
