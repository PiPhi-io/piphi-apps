"""Runtime identity comes only from the process environment."""

import hmac
import json
import logging
import os
from typing import Any
from uuid import UUID

import httpx
from piphi_runtime_kit_python import (
    RuntimeConfigSnapshot,
    build_runtime_auth_headers,
    resolve_core_base_url,
    validate_typed_configs,
)
from piphi_runtime_kit_python.runtime.config_sync import CORE_RUNTIME_CONFIG_FETCH_PATH

from .schemas import DeviceConfig


def identity() -> tuple[str, str]:
    return (
        os.getenv("PIPHI_CONTAINER_ID", "").strip(),
        os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip(),
    )


def managed() -> bool:
    return os.getenv("PIPHI_RUNTIME_MODE", "").strip().lower() == "managed"


def pin_auth(runtime) -> bool:
    # SDK update() ignores empty values, which can retain an earlier identity.
    scope, token = identity()
    runtime.auth.container_id = scope
    runtime.auth.internal_token = token
    return bool(scope and token)


_ALIASES = {"configId": "config_id", "containerId": "container_id", "integrationId": "integration_id"}
_IDENTITIES = frozenset(_ALIASES.values())


def canonical_config(value: Any) -> Any:
    """Collapse Core's aligned aliases before SDK and strict device model validation."""
    if not isinstance(value, dict):
        return value
    data = value.copy()
    for alias, key in _ALIASES.items():
        if alias in data:
            if key in data and data[key] != data[alias]:
                raise ValueError
            data[key] = data.pop(alias)
    if isinstance(data.get("configs"), list):
        data["configs"] = [canonical_config(item) for item in data["configs"]]
    return data


def check_config_json(body: bytes, scope: str, token: str) -> Any:
    """Check before JSON decoding and Pydantic alias selection discard duplicates."""
    installed = os.getenv("PIPHI_INTEGRATION_ID")

    def check(pairs):
        nonlocal installed
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError
            result[key] = value
            name = key.replace("_", "").lower()
            if name in {"configid", "containerid", "integrationid"}:
                if key not in _ALIASES and key not in _IDENTITIES:
                    raise ValueError
                if not isinstance(value, str) or not value or value.strip() != value:
                    raise ValueError
                if name == "containerid" and value != scope:
                    raise ValueError
                if name == "integrationid":
                    if str(UUID(value)) != value or installed not in (None, value):
                        raise ValueError
                    installed = value
            elif name == "internaltoken":
                if key not in ("internal_token", "internalToken") or (
                    not token or not isinstance(value, str) or not hmac.compare_digest(value.encode(), token.encode())
                ):
                    raise ValueError
            elif name == "deviceid" and key not in ("device_id", "deviceId"):
                raise ValueError
        if {"internal_token", "internalToken"} <= result.keys() or {"device_id", "deviceId"} <= result.keys():
            raise ValueError
        data = canonical_config(result)
        if "config_id" in data and "id" in data and data["config_id"] != data["id"]:
            raise ValueError
        return data

    return json.loads(body, object_pairs_hook=check)


async def fetch_core_configs(client: httpx.AsyncClient) -> dict[str, dict[str, Any]] | None:
    """Only authenticated Core rows authorize startup. Empty is distinct from unavailable."""
    scope, token = identity()
    if not scope or not token:
        return None
    base = resolve_core_base_url("http://127.0.0.1:31419")
    try:
        response = await client.get(
            f"{base}{CORE_RUNTIME_CONFIG_FETCH_PATH}",
            params={"container_id": scope},
            headers=build_runtime_auth_headers(container_id=scope, internal_token=token),
            timeout=10.0,
        )
        response.raise_for_status()
        # SDK rehydration applies mounted files first and discards duplicate keys.
        rows = check_config_json(response.content, scope, token)
        if not isinstance(rows, list):
            logging.getLogger(__name__).warning("Core startup configuration unavailable or invalid")
            return None
        configs = {}
        for row in rows:
            data = row.get("config_data") if isinstance(row, dict) else None
            if not isinstance(data, dict) or {"internal_token", "internalToken"} & data.keys():
                raise ValueError
            # Older Core rows only carry the authoritative identity outside config_data.
            key = row.get("config_id", data.get("config_id", data.get("id")))
            if not isinstance(key, str) or not key or key.strip() != key or key in configs:
                raise ValueError
            if any(data.get(field, key) != key for field in ("id", "config_id")):
                raise ValueError
            configs[key] = {**data, "id": key, "config_id": key, "container_id": scope}
            if "integration_id" in row:
                configs[key]["integration_id"] = row["integration_id"]
        return configs
    except (httpx.HTTPError, ValueError, RecursionError):
        logging.getLogger(__name__).warning("Core startup configuration unavailable or invalid")
        return None


def scoped_snapshot(snapshot: RuntimeConfigSnapshot) -> RuntimeConfigSnapshot | None:
    """Validate the entire batch before any reconciliation or hardware access."""
    scope, token = identity()
    if not scope or not token or snapshot.container_id != scope:
        return None
    if snapshot.internal_token is not None and not hmac.compare_digest(
        snapshot.internal_token.encode(), token.encode()
    ):
        return None
    if {"containerId", "internalToken"} & (snapshot.model_extra or {}).keys():
        return None
    for item in snapshot.configs:
        if item.container_id not in (None, scope) or (
            {"containerId", "internalToken", "internal_token"} & (item.model_extra or {}).keys()
        ):
            return None
    try:
        configs = validate_typed_configs(snapshot.configs, DeviceConfig)
    except ValueError:
        return None
    return snapshot.model_copy(update={
        "configs": [item.model_copy(update={"container_id": scope}) for item in configs],
        "internal_token": None,
    })
