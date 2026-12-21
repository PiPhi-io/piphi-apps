from __future__ import annotations

import json
import os
from typing import Any

from fastapi import HTTPException

from .settings import require_mobile_endpoint


def managed_scope() -> tuple[str, str, str]:
    return (
        os.getenv("PIPHI_CONTAINER_ID", "").strip(),
        os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip(),
        os.getenv("PIPHI_INTEGRATION_ID", "").strip(),
    )


def check_scope(key: str, value: object, container: str, installed: str) -> None:
    if key in {"container_id", "containerId"} and value != container:
        raise HTTPException(403, "Runtime scope mismatch")
    if installed and key in {"integration_id", "integrationId"} and value != installed:
        raise HTTPException(403, "Runtime installation mismatch")


def scoped_json(raw: bytes, container: str, installed: str) -> Any:
    # Check every object before decoding or model aliases can hide a conflict.
    def checked(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON field")
            check_scope(key, value, container, installed)
            if key in {"base_url", "baseUrl"}:
                require_mobile_endpoint(value)
            result[key] = value
        return result

    return json.loads(raw, object_pairs_hook=checked)
