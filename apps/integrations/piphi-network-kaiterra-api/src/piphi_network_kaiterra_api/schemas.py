from __future__ import annotations

from uuid import UUID

from piphi_runtime_kit_python import RuntimeConfig
from pydantic import Field, SecretStr, field_validator, model_validator

from .kaiterra import approved_base_url


class DeviceConfig(RuntimeConfig):
    alias: str | None = None
    api_key: SecretStr
    base_url: str | None = None
    device_udid: SecretStr
    poll_interval_seconds: int = Field(default=300, ge=60, le=86400)

    @field_validator("device_udid")
    @classmethod
    def validate_device_udid(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        try:
            normalized = str(UUID(raw))
        except ValueError as exc:
            raise ValueError("device_udid must be a Kaiterra UUID") from exc
        return SecretStr(normalized)

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("api_key is required")
        return value

    @model_validator(mode="before")
    @classmethod
    def validate_base_url(cls, value: object) -> object:
        if isinstance(value, dict):
            approved_base_url(value.get("base_url"))
            approved_base_url(value.get("baseUrl"))
        return value
