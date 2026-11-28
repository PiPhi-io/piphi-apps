from __future__ import annotations

import datetime as dt

from pydantic import Field, SecretStr, field_validator
from piphi_runtime_kit_python import RuntimeConfig


class DeviceConfig(RuntimeConfig):
    site_id: int = Field(gt=0)
    access_token: SecretStr
    refresh_token: SecretStr
    token_expires_at: dt.datetime
    alias: str | None = "SolarEdge site"
    poll_interval_seconds: int = Field(default=3600, ge=900, le=86400)
    summary_interval_seconds: int = Field(default=3600, ge=3600, le=86400)

    @field_validator("alias")
    @classmethod
    def normalize_alias(cls, value: str | None) -> str | None:
        return value.strip() if value and value.strip() else None

    def secret_access_token(self) -> str:
        return self.access_token.get_secret_value()

    def secret_refresh_token(self) -> str:
        return self.refresh_token.get_secret_value()

    @field_validator("token_expires_at")
    @classmethod
    def require_aware_expiry(cls, value: dt.datetime) -> dt.datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("token_expires_at must include a timezone")
        return value.astimezone(dt.timezone.utc)
