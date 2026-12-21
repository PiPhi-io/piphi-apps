from __future__ import annotations

import os
import secrets

from fastapi import HTTPException, Request
from piphi_runtime_kit_python import RuntimeConfigSnapshot, validate_typed_configs

from .schemas import DeviceConfig

TOKEN = "x-piphi-integration-token"
CONTAINER = "x-container-id"


def provisioned_pair() -> tuple[str, str]:
    from .state import runtime

    # The SDK bootstraps this context at startup. Never combine two partial
    # identities or accept a request/snapshot as a source of authority.
    container = os.getenv("PIPHI_CONTAINER_ID", "").strip()
    token = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
    if not container and not token:
        container, token = runtime.auth.container_id, runtime.auth.internal_token
    if (
        not all(v and v.isascii() and v.isprintable() and " " not in v and "," not in v
                for v in (container, token))
        or (runtime.auth.container_id and runtime.auth.container_id != container)
        or (runtime.auth.internal_token and runtime.auth.internal_token != token)
    ):
        raise HTTPException(status_code=503, detail="runtime authentication is not configured")
    return container, token


def authorize_runtime_request(request: Request) -> None:
    container, token = provisioned_pair()
    headers = request.headers
    # Core may mirror the same token as Bearer. It is never a substitute.
    if (
        headers.getlist(CONTAINER) != [container]
        or "x-piphi-container-id" in headers
        or len(headers.getlist(TOKEN)) != 1
        or not secrets.compare_digest(headers[TOKEN].encode(), token.encode())
        or ("authorization" in headers and (
            len(headers.getlist("authorization")) != 1
            or not secrets.compare_digest(headers["authorization"].encode(), f"Bearer {token}".encode())
        ))
    ):
        raise HTTPException(status_code=401, detail="invalid runtime authentication")


def _check_scope(payload: DeviceConfig | RuntimeConfigSnapshot) -> str:
    container, token = provisioned_pair()
    if (
        payload.container_id not in (None, container)
        or getattr(payload, "containerId", container) != container
        or any(
            value is not None and (not isinstance(value, str) or not secrets.compare_digest(value.encode(), token.encode()))
            for value in (getattr(payload, "internal_token", None), getattr(payload, "internalToken", None))
        )
    ):
        raise HTTPException(status_code=401, detail="invalid runtime container scope")
    return container


def scoped_config(config: DeviceConfig) -> DeviceConfig:
    container = _check_scope(config)
    return config.model_copy(update={"container_id": container})


def scoped_snapshot(snapshot: RuntimeConfigSnapshot) -> RuntimeConfigSnapshot:
    _check_scope(snapshot)
    configs = [scoped_config(config) for config in validate_typed_configs(snapshot.configs, DeviceConfig)]
    if len(configs) > 1:
        raise HTTPException(status_code=409, detail="BLE gateway accepts one service configuration")
    return snapshot.model_copy(update={"configs": configs})
