from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import RuntimeConfig
from piphi_runtime_kit_python import RuntimeConfigSnapshot as KitRuntimeConfigSnapshot
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def canonical_config(data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    data = data.copy()
    for alias, key in (("configId", "config_id"), ("containerId", "container_id"),
                       ("integrationId", "integration_id"), ("deviceId", "device_id")):
        if alias in data:
            if key in data and data[key] != data[alias]:
                raise HTTPException(403, "conflicting config aliases")
            data[key] = data.pop(alias)
    if "id" in data and data.get("config_id") not in (None, data["id"]):
        raise HTTPException(403, "conflicting config ids")
    return data


class AwairElement(RuntimeConfig):
    _canonical = model_validator(mode="before")(canonical_config)
    config_id: str | None = None
    device_ip: str = Field(min_length=1, max_length=255)
    device_identity: str = Field(min_length=3, max_length=128)
    container_id: str | None = None
    integration_id: str | None = None
    device_mac: str | None = None
    poll_interval_seconds: int = Field(default=30, ge=10, le=3600)
    model_config = ConfigDict(extra="forbid")

    @field_validator("device_ip", "device_identity")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value must not be empty")
        return value

    @field_validator("device_identity")
    @classmethod
    def validate_awair_identity(cls, value: str) -> str:
        if value.startswith("awair-element_") and value.removeprefix("awair-element_").isdigit():
            return value
        normalized = value.upper()
        prefix = "AWAIR-ELEM-"
        suffix = normalized.removeprefix(prefix)
        if not normalized.startswith(prefix) or not suffix or not all(
            character.isalnum() or character in "-_" for character in suffix
        ):
            raise ValueError("device_identity must be a discovered AWAIR-ELEM-* identity")
        return normalized


class DeconfigureConfig(BaseModel):
    config: dict

    @model_validator(mode="before")
    @classmethod
    def check_target(cls, data):
        data = canonical_config(data)
        if isinstance(data, dict) and isinstance(data.get("config"), dict):
            config = canonical_config(data["config"])
            target = config.get("config_id") or config.get("id")
            if any(data[key] != target for key in ("id", "config_id") if key in data):
                raise HTTPException(403, "conflicting config ids")
            data["config"] = config
        return data


class RuntimeConfigSnapshot(KitRuntimeConfigSnapshot):
    _canonical = model_validator(mode="before")(canonical_config)
    configs: list[AwairElement] = Field(default_factory=list)


class RuntimeConfigSyncResponse(BaseModel):
    status: str
    container_id: str
    reason: str | None = None
    generation: int | None = None
    applied: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    active_config_ids: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class CommandRequest(BaseModel):
    command: str
    contract_version: str | None = None
    entity_id: str | None = None
    device_id: str | None = None
    config_id: str | None = None
    capability: str | None = None
    capability_requirements: list[str] = Field(default_factory=list)
    args: dict = Field(default_factory=dict)
    params: dict = Field(default_factory=dict)
    target: dict = Field(default_factory=dict)
    runtime: dict = Field(default_factory=dict)


class EventRequest(BaseModel):
    event_type: str
    source: str | None = None
    payload: dict = Field(default_factory=dict)
