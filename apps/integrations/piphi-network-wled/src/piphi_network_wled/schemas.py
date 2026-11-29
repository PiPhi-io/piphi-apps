from __future__ import annotations

from piphi_runtime_kit_python import RuntimeConfig
from pydantic import ConfigDict, Field, field_validator


class DeviceConfig(RuntimeConfig):
    model_config = ConfigDict(extra="forbid")

    host: str
    alias: str | None = None
    poll_interval_seconds: int = Field(default=30, ge=15, le=900)
    reconciliation_interval_seconds: int = Field(default=120, ge=30, le=900)

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        from .wled_client import local_endpoint

        name = local_endpoint(value)
        return name
