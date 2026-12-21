from __future__ import annotations

from typing import Any

from piphi_runtime_kit_python import RuntimeConfig
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


class ProviderSettings(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def reject_legacy_settings(cls, data: Any) -> Any:
        if isinstance(data, dict) and "simulation_mode" in data:
            # A model-level ValueError would reflect the entire PAT-bearing body.
            raise ValidationError.from_exception_data(cls.__name__, [
                {"type": "extra_forbidden", "loc": ("simulation_mode",), "input": None}
            ])
        return data


class ThinQDeviceConfig(RuntimeConfig, ProviderSettings):
    config_id: str | None = None
    device_id: str
    device_name: str | None = None
    device_type: str
    access_token: str
    country_code: str
    account_id: str | None = None
    client_id: str | None = None
    alias: str | None = None
    poll_interval_seconds: int | None = 60
    push_events_enabled: bool = False
    integration_id: str | None = None
    container_id: str | None = None
    model_config = ConfigDict(extra="allow")

    @field_validator("access_token")
    @classmethod
    def require_live_credentials(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("access_token is required")
        return value


class ThinQDiscoveryRequest(ProviderSettings):
    access_token: str = ""
    country_code: str = "US"
    client_id: str | None = None


class DeconfigureConfig(BaseModel):
    config: dict[str, Any]


class RuntimeConfigSnapshot(ProviderSettings):
    container_id: str
    integration_id: str | None = None
    driver_pid: int | None = None
    reason: str | None = None
    generation: int | None = None
    configs: list[ThinQDeviceConfig] = Field(default_factory=list)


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
    entity_id: str | None = None
    device_id: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)
