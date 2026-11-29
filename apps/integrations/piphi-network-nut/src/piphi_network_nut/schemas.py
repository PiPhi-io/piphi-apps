from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator
from piphi_runtime_kit_python import RuntimeConfig


class DeviceConfig(RuntimeConfig):
    host: str
    port: int = Field(default=3493, ge=1, le=65535)
    alias: str | None = None
    username: str | None = None
    password: str | None = None
    tls_policy: Literal["required", "preferred", "disabled"] = "required"
    custom_ca_path: str | None = None
    poll_interval_seconds: int = Field(default=30, ge=5, le=3600)
    stale_after_seconds: int = Field(default=120, ge=15, le=86400)

    @model_validator(mode="after")
    def validate_security(self) -> "DeviceConfig":
        self.host = self.host.strip().rstrip(".").lower()
        if not self.host or any(ord(char) < 33 for char in self.host):
            raise ValueError("host must be a non-empty DNS name or IP address")
        if bool(self.username) != bool(self.password):
            raise ValueError("username and password must be supplied together")
        if any(value and any(char in "\r\n\x00" for char in value) for value in (self.username, self.password)):
            raise ValueError("credentials must not contain protocol control characters")
        if self.username and self.tls_policy != "required":
            raise ValueError("credentials require tls_policy=required")
        if self.custom_ca_path and self.tls_policy != "required":
            raise ValueError("custom_ca_path requires tls_policy=required")
        return self
