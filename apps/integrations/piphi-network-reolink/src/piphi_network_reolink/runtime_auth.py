from __future__ import annotations

import hmac
import json
import os

from fastapi import HTTPException, Request
from piphi_runtime_kit_python import RuntimeConfigSnapshot
from pydantic import AliasChoices, Field, field_validator

from .schemas import DeviceConfig
from .settings import INTEGRATION_ID


class ScopedSnapshot(RuntimeConfigSnapshot):
    container_id: str = Field(validation_alias=AliasChoices("container_id", "containerId"))
    configs: list[DeviceConfig]

    @field_validator("configs")
    @classmethod
    def unique_configs(cls, configs: list[DeviceConfig]) -> list[DeviceConfig]:
        if len({config.config_id or config.id for config in configs}) != len(configs):
            raise ValueError("Duplicate configuration")
        return configs

    def bind_configs(self, integration: str) -> ScopedSnapshot:
        scope = {"container_id": self.container_id, "integration_id": integration}
        configs = [item.model_copy(update=scope) for item in self.configs]
        return self.model_copy(update={**scope, "configs": configs})


def managed_credentials() -> tuple[str, str, str]:
    container = os.getenv("PIPHI_CONTAINER_ID", "").strip()
    token = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
    integration = os.getenv("PIPHI_INTEGRATION_ID", INTEGRATION_ID)
    if any(not value or "," in value or value.strip() != value for value in (container, token, integration)):
        return "", "", ""
    return container, token, integration


def check_scope(pairs, container: str, integration: str, *, allow_aliases: bool = False) -> None:
    seen = set()
    for key, value in pairs:
        if key in ("container_id", "containerId"):
            field, expected = "container", container
        elif key in ("integration_id", "integrationId"):
            field, expected = "integration", integration
        elif key in ("internal_token", "internalToken", "integration_internal_token", "integrationInternalToken"):
            raise HTTPException(401, "Runtime credentials must use headers")
        else:
            continue
        identifier = key if allow_aliases else field
        if identifier in seen or value != expected:
            raise HTTPException(401, "Invalid runtime scope")
        seen.add(identifier)


def scoped_json(raw: bytes, container: str, integration: str):
    # Inspect every object before JSON decoding or model aliases erase conflicts.
    def checked_object(pairs):
        check_scope(pairs, container, integration, allow_aliases=integration != INTEGRATION_ID)
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate JSON field")
        return obj

    return json.loads(raw, object_pairs_hook=checked_object)


def check_config_identity(data: dict, expected: str | None = None) -> str | None:
    for key in ("id", "config_id", "configId"):
        if key in data:
            value = data[key]
            if not isinstance(value, str) or not value.strip() or (expected is not None and expected != value):
                raise ValueError("Invalid configuration identity")
            expected = value
    return expected


async def authorize_runtime_request(request: Request) -> None:
    identity = managed_credentials()
    container, token, integration = identity
    if not container or getattr(request.app.state, "identity", identity) != identity:
        raise HTTPException(503, "Runtime authentication is not configured")
    tokens = request.headers.getlist("X-PiPhi-Integration-Token")
    if (
        request.headers.getlist("X-Container-Id") != [container]
        or len(tokens) != 1
        or not hmac.compare_digest(tokens[0].encode(), token.encode())
        or "authorization" in request.headers
    ):
        raise HTTPException(401, "Invalid runtime authentication")
    check_scope(request.query_params.multi_items(), container, integration)
    if raw := await request.body():
        try:
            data = scoped_json(raw, container, integration)
            if isinstance(data, dict) and request.url.path in ("/config", "/config/sync", "/deconfigure"):
                key = check_config_identity(data)
                if request.url.path == "/deconfigure" and "config" in data:
                    if not isinstance(data["config"], dict):
                        raise ValueError("Invalid configuration")
                    check_config_identity(data["config"], key)
                if request.url.path == "/config/sync" and isinstance(data.get("configs"), list):
                    for item in data["configs"]:
                        if isinstance(item, dict):
                            check_config_identity(item)
        except (ValueError, RecursionError):
            raise HTTPException(422, "Invalid request body") from None
    if managed_credentials() != identity:
        raise HTTPException(503, "Runtime authentication changed")
    request.state.container_id = container
    request.state.integration_id = integration
