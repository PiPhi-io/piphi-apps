"""Validate a complete generation before starting any gateway consumer."""
from __future__ import annotations

import httpx
from fastapi import HTTPException
from piphi_runtime_kit_python import (
    fetch_core_runtime_config_snapshot,
    resolve_runtime_config_snapshot_path,
    RuntimeConfigSnapshot,
    validate_typed_configs,
)

from .destination import CredentialConflict
from .runtime_auth import provisioned_identity, validate_scope
from .schemas import DeviceConfig


async def rehydrate_runtime_configs(*, runtime_context, client, apply_snapshot) -> bool:
    identity = provisioned_identity()
    if not identity:
        return False
    container, token = identity
    runtime_context.auth.update(container_id=container, internal_token=token)

    async def restore(snapshot) -> bool:
        if snapshot is None:
            return True
        try:
            validate_scope(snapshot.model_dump(exclude={"configs"}, exclude_unset=True), identity)
            for config in snapshot.configs:
                validate_scope(config.model_dump(exclude_unset=True), identity)
            configs = validate_typed_configs(snapshot.configs, DeviceConfig)
        except (HTTPException, ValueError):
            return False
        for config in configs:
            config.container_id = container
        try:
            await apply_snapshot(snapshot.model_copy(update={"configs": configs, "internal_token": None}))
        except CredentialConflict:
            return False
        return True

    # The kit loader conflates a missing file with an invalid mounted identity.
    path = resolve_runtime_config_snapshot_path(container_id=container)
    try:
        cached = RuntimeConfigSnapshot.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        cached = None
    except (OSError, ValueError):
        return False
    if not await restore(cached):
        return False
    try:
        current = await fetch_core_runtime_config_snapshot(runtime_context=runtime_context, client=client)
    except (httpx.HTTPError, ValueError, TypeError):
        # An unavailable Core must not invalidate an already verified cache.
        return True
    return await restore(current)
