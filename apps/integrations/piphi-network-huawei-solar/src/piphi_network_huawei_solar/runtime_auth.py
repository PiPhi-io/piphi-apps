from __future__ import annotations

import hmac
import json
import os

from fastapi import HTTPException, Request
from piphi_runtime_kit_python import RuntimeAuthContext, RuntimeConfigSnapshot
from pydantic import AliasChoices, Field

from .schemas import DeviceConfig


def _provisioned() -> RuntimeAuthContext | None:
    container = os.getenv("PIPHI_CONTAINER_ID", "").strip()
    token = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
    if not container or not token or "," in container or "," in token:
        return None
    return RuntimeAuthContext(container_id=container, internal_token=token)


class RuntimeScope:
    """Bind process-local work to one managed identity until lifespan cleanup."""

    owner: RuntimeAuthContext | None = None
    integration_id: str = ""

    def reset(self) -> None:
        self.owner = None
        self.integration_id = ""

    def current(self) -> RuntimeAuthContext | None:
        auth = _provisioned()
        installation = os.getenv("PIPHI_INTEGRATION_ID", "").strip()
        if self.owner is None:
            self.owner = auth
            self.integration_id = installation
        if auth != self.owner or installation != self.integration_id:
            return None
        return self.owner

    def owns(self, registry) -> bool:
        auth = self.current()
        return auth is not None and all(
            entry.get("container_id") == auth.container_id for entry in registry.entries.values()
        )


scope = RuntimeScope()
managed_auth = scope.current


class ScopedTelemetry:
    """Check the binding again when the SDK task runs, including each retry."""

    def __init__(self, client, registry, entry):
        self.client = client
        self.registry = registry
        self.entry = entry

    async def send_metrics(self, **kwargs):
        if (managed_auth() is kwargs["auth_context"]
                and self.registry.get(kwargs["config_id"]) is self.entry):
            await self.client.send_metrics(**kwargs)


def _check_scope(pairs, container: str) -> None:
    seen = set()
    for key, value in pairs:
        if key in ("container_id", "containerId"):
            if key in seen or value != container:
                raise HTTPException(401, "Invalid runtime scope")
            seen.add(key)


def scoped_json(raw: bytes, container: str):
    # Inspect every object before JSON decoding collapses duplicate keys.
    def checked(pairs):
        _check_scope(pairs, container)
        return dict(pairs)

    return json.loads(raw, object_pairs_hook=checked)


async def authorize(request: Request) -> None:
    auth = managed_auth()
    if auth is None:
        raise HTTPException(503, "Runtime authentication is not configured")
    tokens = request.headers.getlist("X-PiPhi-Integration-Token")
    if (
        len(tokens) != 1
        or not hmac.compare_digest(tokens[0].encode(), auth.internal_token.encode())
        or request.headers.getlist("X-Container-Id") != [auth.container_id]
    ):
        raise HTTPException(401, "Invalid runtime authentication")
    _check_scope(request.query_params.multi_items(), auth.container_id)
    if request.method == "POST" and (raw := await request.body()):
        try:
            scoped_json(raw, auth.container_id)
        except (ValueError, RecursionError):
            raise HTTPException(422, "Invalid request body") from None
    request.state.container_id = auth.container_id


class ScopedSnapshot(RuntimeConfigSnapshot):
    container_id: str = Field(validation_alias=AliasChoices("container_id", "containerId"))
    configs: list[DeviceConfig] = Field(default_factory=list)

    def bound(self) -> ScopedSnapshot:
        configs = [config.model_copy(update={"container_id": self.container_id}) for config in self.configs]
        return self.model_copy(update={"configs": configs, "internal_token": None})
