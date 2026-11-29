from __future__ import annotations

from pydantic import Field, SecretStr, field_validator
from piphi_runtime_kit_python import RuntimeConfig


class DeviceConfig(RuntimeConfig):
    uri: str
    alias: str | None = None
    username: str | None = None
    password: SecretStr | None = None
    ca_cert_path: str | None = None
    poll_interval_seconds: int = Field(default=60, ge=30, le=3600)
    request_timeout_seconds: int = Field(default=8, ge=3, le=30)
    stale_after_seconds: int = Field(default=180, ge=60, le=86400)

    @field_validator("uri")
    @classmethod
    def normalize_uri(cls, value: str) -> str:
        return value.strip()

    @field_validator("ca_cert_path")
    @classmethod
    def mounted_ca_only(cls, value: str | None) -> str | None:
        if value is None:
            return None
        path = value.strip()
        if not path.startswith("/run/secrets/"):
            raise ValueError("Custom CA files must be mounted below /run/secrets")
        return path
