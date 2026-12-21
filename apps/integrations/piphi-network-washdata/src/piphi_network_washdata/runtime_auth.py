"""Provisioning is authoritative. Validate raw scope before SDK/Pydantic projection."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from dataclasses import dataclass, field
from math import isfinite
from typing import Any

from fastapi import HTTPException, Request
from piphi_runtime_kit_python import RuntimeConfigSnapshot, resolve_core_base_url
from pydantic import AliasChoices, Field, model_validator

from .schemas import DeviceConfig


@dataclass(frozen=True)
class Owner:
    container: str
    installation: str
    token: str = field(repr=False)

    @property
    def fingerprint(self) -> str:
        return digest([self.container, self.installation, self.token])


def digest(value: Any) -> str:
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


CORE_URL = resolve_core_base_url("http://127.0.0.1:31419") or "http://127.0.0.1:31419"


def provisioned() -> Owner:
    owner = Owner(
        os.getenv("PIPHI_CONTAINER_ID", "").strip(),
        os.getenv("PIPHI_INTEGRATION_ID", "").strip(),
        os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip(),
    )
    if not all(
        value and value.isascii() and "," not in value and value.isprintable()
        for value in (owner.container, owner.token)
    ):
        raise HTTPException(503, "Runtime identity not provisioned")
    return owner


def _name(key: str) -> str:
    return key.lower().replace("_", "").replace("-", "")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate field")
    return obj


def check_scope(data: Any, owner: Owner, config_id: str | None = None) -> None:
    if isinstance(data, list):
        for item in data:
            check_scope(item, owner, config_id)
    elif isinstance(data, dict):
        aliases = {}
        for key, value in data.items():
            name = _name(key)
            if (
                name in {"containerid", "piphicontainerid", "xcontainerid", "xpiphicontainerid"}
                and value != owner.container
            ):
                raise ValueError("Container mismatch")
            if (
                name in {"integrationid", "xpiphiintegrationid", "xintegrationid"}
                and value is not None
                and value != owner.installation
            ):
                raise ValueError("Installation mismatch")
            if name == "configid" and config_id is not None and value != config_id:
                raise ValueError("Config mismatch")
            if (
                name
                in {
                    "configid",
                    "integrationid",
                    "deviceid",
                    "entityid",
                    "idempotencykey",
                    "deletedconfigids",
                }
                and aliases.setdefault(name, value) != value
            ):
                raise ValueError("Conflicting identity")
            if (
                name
                in {
                    "internaltoken",
                    "integrationtoken",
                    "integrationinternaltoken",
                    "piphiintegrationinternaltoken",
                    "xpiphiintegrationtoken",
                    "authorization",
                }
                and value is not None
            ):
                raise ValueError("Unexpected credentials")
            if owner.token in key:
                raise ValueError("Credential in data")
            check_scope(value, owner, config_id)
    elif isinstance(data, str) and owner.token in data:
        raise ValueError("Credential in data")
    elif isinstance(data, float) and not isfinite(data):
        raise ValueError("Invalid number")


def check_config(data: dict, owner: Owner, expected: str | None = None) -> str:
    key = data.get("id", expected)
    if (
        not isinstance(key, str)
        or not key
        or key.strip() != key
        or (expected is not None and key != expected)
    ):
        raise ValueError("Invalid configuration identity")
    check_scope(data, owner, key)
    return key


class ScopedSnapshot(RuntimeConfigSnapshot):
    container_id: str = Field(validation_alias=AliasChoices("container_id", "containerId"))
    configs: list[DeviceConfig]

    @model_validator(mode="after")
    def distinct(self):
        keys = {item.id for item in self.configs}
        if len(keys) != len(self.configs) or keys.intersection(self.deleted_config_ids):
            raise ValueError("Ambiguous configuration set")
        return self


def scoped_json(raw: bytes, owner: Owner):
    data = json.loads(raw, object_pairs_hook=_unique)
    check_scope(data, owner)
    return data


async def authenticate(request: Request, owner: Owner) -> None:
    tokens = request.headers.getlist("X-PiPhi-Integration-Token")
    if (
        len(tokens) != 1
        or not secrets.compare_digest(tokens[0].encode(), owner.token.encode())
        or request.headers.getlist("X-Container-Id") != [owner.container]
        or "authorization" in request.headers
        or "x-piphi-container-id" in request.headers
    ):
        raise HTTPException(401, "Invalid runtime authentication")
    for header in ("X-Integration-Id", "X-PiPhi-Integration-Id"):
        if header in request.headers and request.headers.getlist(header) != [owner.installation]:
            raise HTTPException(403, "Invalid runtime scope")
    try:
        path = request.scope["path"].rstrip("/")
        query = _unique(request.query_params.multi_items())
        check_scope(query, owner)
        if owner.token in path:
            raise ValueError("Credential in path")
        raw = await request.body()
        data = scoped_json(raw, owner) if raw else {}
        if not isinstance(data, dict):
            raise TypeError("Expected object")
        if path == "/config":
            check_scope(query, owner, check_config(data, owner))
        elif path == "/config/sync":
            configs = data.get("configs")
            if not isinstance(configs, list):
                raise ValueError("Missing configs")
            for item in configs:
                if not isinstance(item, dict):
                    raise TypeError("Invalid config")
                check_config(item, owner)
        elif path == "/deconfigure" or path.startswith("/deconfigure/"):
            expected = (
                path.removeprefix("/deconfigure/")
                if path != "/deconfigure"
                else data.get("config_id", data.get("configId"))
            )
            key = check_config(data, owner, expected)
            check_scope(query, owner, key)
            # Core wraps its saved configuration here. Ordinary provider
            # child objects can have independent `id` fields.
            if "config" in data:
                if not isinstance(data["config"], dict):
                    raise TypeError("Invalid configuration")
                check_config(data["config"], owner, key)
    except (TypeError, ValueError, RecursionError):
        raise HTTPException(422, "Invalid runtime request") from None
