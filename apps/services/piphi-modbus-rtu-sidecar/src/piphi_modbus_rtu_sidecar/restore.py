from __future__ import annotations

import json
import os
from typing import Any

from piphi_runtime_kit_python import RuntimeConfigSnapshot, build_runtime_config_snapshot_from_core_rows
from pydantic import Field

from .authorization import sidecar_token
from .schemas import DeviceConfig


def restore_identity(runtime_context) -> tuple[str, str] | None:
    container = os.getenv("PIPHI_CONTAINER_ID", "").strip()
    internal = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
    if not sidecar_token() or not container or not internal:
        return None
    if runtime_context.auth.resolve() != (container, internal):
        return None
    return container, internal


def _scoped_json(raw: bytes, container: str) -> Any:
    # Check every object before JSON or the SDK can collapse aliases or drop row metadata.
    def checked_object(pairs):
        result = {}
        for key, value in pairs:
            if key in ("container_id", "containerId"):
                key = "container_id"
                if value != container:
                    raise ValueError("invalid_container_scope")
            elif key == "configId":
                key = "config_id"
            if key in result:
                raise ValueError("duplicate_snapshot_field")
            result[key] = value
        return result

    return json.loads(raw, object_pairs_hook=checked_object)


class ScopedSnapshot(RuntimeConfigSnapshot):
    generation: int | None = Field(default=None, strict=True, ge=0, le=2**63 - 1)
    configs: list[DeviceConfig]


def parse_snapshot(raw: bytes, container: str) -> ScopedSnapshot:
    payload = _scoped_json(raw, container)
    if not isinstance(payload, dict) or payload.get("container_id") != container:
        raise ValueError("invalid_container_scope")
    snapshot = ScopedSnapshot.model_validate(payload)
    for config in snapshot.configs:
        config.container_id = container
    return snapshot


def parse_core_rows(raw: bytes, container: str) -> RuntimeConfigSnapshot:
    rows = _scoped_json(raw, container)
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not isinstance(row.get("config_data"), dict) for row in rows
    ):
        raise ValueError("invalid_core_rows")
    # The SDK otherwise supplies a missing container ID. Never infer that
    # a parent-owned config belongs to the sidecar from the query alone.
    if any(
        row.get("container_id", row["config_data"].get("container_id")) != container
        for row in rows
    ):
        raise ValueError("missing_core_row_scope")
    return build_runtime_config_snapshot_from_core_rows(
        rows, container_id=container, config_model=DeviceConfig, snapshot_model=ScopedSnapshot,
    )
