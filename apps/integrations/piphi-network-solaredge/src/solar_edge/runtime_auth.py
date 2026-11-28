from __future__ import annotations

import secrets
from typing import Any

from fastapi import HTTPException, Request
from piphi_runtime_kit_python import extract_runtime_auth_headers


def authorize_runtime_request(request: Request, *, runtime_context: Any, allow_bootstrap: bool = False) -> None:
    parsed = extract_runtime_auth_headers(request.headers)
    container_id = str(parsed.container_id or "").strip()
    token = str(parsed.internal_token or "").strip()
    if not container_id or not token:
        raise HTTPException(status_code=401, detail="Complete runtime authentication is required")
    expected_container, expected_token = runtime_context.auth.resolve()
    if expected_container or expected_token:
        if not expected_container or not expected_token:
            raise HTTPException(status_code=503, detail="Runtime authentication is incomplete")
        if not (secrets.compare_digest(container_id, expected_container) and secrets.compare_digest(token, expected_token)):
            raise HTTPException(status_code=401, detail="Invalid runtime authentication")
        return
    if not allow_bootstrap:
        raise HTTPException(status_code=503, detail="Runtime authentication is not configured")
    runtime_context.auth.update(container_id=container_id, internal_token=token)
