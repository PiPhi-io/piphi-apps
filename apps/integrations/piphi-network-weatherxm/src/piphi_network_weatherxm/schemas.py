from __future__ import annotations

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from piphi_runtime_kit_python import RuntimeConfig, RuntimeConfigSnapshot

from .settings import require_mobile_endpoint


class DeviceConfig(RuntimeConfig):
    station_id: str = Field(min_length=1, validation_alias=AliasChoices("station_id", "stationId"))
    host: str | None = None
    alias: str | None = None
    api_token: SecretStr | None = None
    username: SecretStr | None = None
    password: SecretStr | None = None
    base_url: str | None = None
    poll_interval_seconds: int = Field(default=300, ge=15)
    service_name: str | None = None

    @model_validator(mode="after")
    def validate_identity(self) -> "DeviceConfig":
        require_mobile_endpoint((self.model_extra or {}).get("baseUrl"))
        if not self.id.strip() or self.id != self.id.strip() or self.config_id not in (None, self.id):
            raise ValueError("A single configuration identity is required")
        for alias, expected in (("configId", self.id), ("deviceId", self.device_id),
                                ("stationId", self.station_id)):
            if alias in (self.model_extra or {}) and self.model_extra[alias] != expected:
                raise ValueError("Conflicting configuration identity")
        return self

    @field_validator("station_id")
    @classmethod
    def validate_station_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("station_id is required")
        return value

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str | None) -> str | None:
        require_mobile_endpoint(value)
        return value


class ScopedSnapshot(RuntimeConfigSnapshot):
    container_id: str = Field(validation_alias=AliasChoices("container_id", "containerId"))
    configs: list[DeviceConfig]
    generation: int | None = Field(default=None, strict=True, ge=0)
