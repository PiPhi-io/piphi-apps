from __future__ import annotations

import os
import re
import secrets

from fastapi import HTTPException, Request


def sidecar_token() -> str:
    token = os.getenv("PIPHI_MODBUS_SIDECAR_TOKEN", "")
    internal = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
    if token == "replace-with-a-long-random-token" or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token):
        return ""
    return "" if secrets.compare_digest(token.encode(), internal.encode()) else token


def authorize_sidecar_request(request: Request) -> None:
    expected = sidecar_token()
    if not expected:
        raise HTTPException(status_code=503, detail="Sidecar authentication is not configured")
    values = request.headers.getlist("authorization")
    scheme, _, credential = (values[0] if len(values) == 1 else "").partition(" ")
    if (
        scheme.lower() != "bearer"
        or "x-piphi-integration-token" in request.headers
        or "x-container-id" in request.headers
        or not credential.isascii()
        or not secrets.compare_digest(credential, expected)
    ):
        raise HTTPException(status_code=401, detail="Invalid sidecar authentication")
