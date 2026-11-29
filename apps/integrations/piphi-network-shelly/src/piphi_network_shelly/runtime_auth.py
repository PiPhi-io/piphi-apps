from __future__ import annotations

import os
import secrets
from typing import Any

from fastapi import HTTPException, Request
from piphi_runtime_kit_python import RuntimeAuthHeaders, extract_runtime_auth_headers

from .state import runtime


def authorize_runtime_request(
    request: Request,
    *,
    allow_bootstrap: bool = False,
    payload_container_id: Any | None = None,
) -> RuntimeAuthHeaders:
    parsed = extract_runtime_auth_headers(request.headers)
    received_id = str(parsed.container_id or "").strip()
    received_token = str(parsed.internal_token or "").strip()
    payload_id = str(payload_container_id or "").strip()
    expected_id, expected_token = runtime.auth.resolve()
    if expected_id or expected_token:
        if not expected_id or not expected_token:
            raise HTTPException(503, "Runtime authentication is incomplete")
        if not received_id or not received_token:
            raise HTTPException(401, "Complete runtime authentication is required")
        if not (
            secrets.compare_digest(received_id, expected_id)
            and secrets.compare_digest(received_token, expected_token)
        ):
            raise HTTPException(401, "Invalid runtime authentication")
        if payload_id and not secrets.compare_digest(payload_id, received_id):
            raise HTTPException(401, "Runtime container scope does not match payload")
        return parsed
    if allow_bootstrap and received_id and received_token:
        if payload_id and not secrets.compare_digest(payload_id, received_id):
            raise HTTPException(401, "Runtime container scope does not match payload")
        runtime.auth.update(container_id=received_id, internal_token=received_token)
        return parsed
    if os.getenv("PIPHI_ENV", "").lower() == "production":
        raise HTTPException(503, "Runtime authentication is not configured")
    return parsed
