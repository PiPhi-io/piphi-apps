from __future__ import annotations

from typing import Any

from pydantic import AliasChoices, Field, field_validator, model_validator
from piphi_runtime_kit_python import RuntimeConfig, RuntimeConfigSnapshot

from .tariffs import normalize_codes


class DeviceConfig(RuntimeConfig):
    host: str = "api.octopus.energy"
    alias: str | None = Field(default=None, max_length=100)
    poll_interval_seconds: int = Field(default=300, ge=60, le=3600)
    service_name: str | None = None
    product_code: str
    tariff_code: str

    @model_validator(mode="before")
    @classmethod
    def reject_unsupported_scope(cls, value: Any) -> Any:
        if isinstance(value, dict):
            forbidden = {
                "api_key", "access_token", "account_id", "base_url", "client_secret",
                "meter_mpan", "meter_mprn", "meter_serial", "password", "refresh_token",
                "standing_charge", "export", "gas", "registers",
            }
            supplied = sorted(forbidden.intersection(value))
            if supplied:
                raise ValueError(
                    "Octopus public unit-rate configuration does not accept account, meter, "
                    f"endpoint, or unsupported product fields: {', '.join(supplied)}"
                )
        return value

    @field_validator("product_code", "tariff_code", mode="before")
    @classmethod
    def normalize_code(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("product and tariff codes are required")
        return value.strip().upper()

    @model_validator(mode="after")
    def validate_supported_tariff(self) -> "DeviceConfig":
        normalize_codes(self.product_code, self.tariff_code)
        if self.host != "api.octopus.energy":
            raise ValueError("The Octopus API origin is fixed")
        return self


class DeviceSnapshot(RuntimeConfigSnapshot):
    container_id: str = Field(validation_alias=AliasChoices("container_id", "containerId"))
    integration_id: str | None = Field(default=None, validation_alias=AliasChoices("integration_id", "integrationId"))
    configs: list[DeviceConfig] = Field(default_factory=list)
