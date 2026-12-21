from __future__ import annotations

import ipaddress
import re
from pathlib import PurePosixPath
from typing import Literal

from piphi_runtime_kit_python import RuntimeConfig
from pydantic import Field, SecretStr, field_validator, model_validator

LOCAL_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?\Z")


class DeviceConfig(RuntimeConfig):
    host: str
    alias: str | None = None
    port: int = Field(default=80, ge=1, le=65535)
    scheme: Literal["http", "https"] = "http"
    username: Literal["admin"] = "admin"
    password: SecretStr | None = None
    custom_ca_path: str | None = None
    reconcile_interval_seconds: int = Field(default=60, ge=15, le=3600)
    stale_after_seconds: int = Field(default=180, ge=30, le=7200)
    allowed_switches: list[int] = Field(default_factory=list, max_length=32)

    @model_validator(mode="before")
    @classmethod
    def consistent_identity(cls, value):
        if isinstance(value, dict) and any(
            value[key] != value.get("id") for key in ("config_id", "configId") if key in value
        ):
            raise ValueError("Conflicting configuration identity")
        return value

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        host = value.strip().lower().rstrip(".")
        if not host or any(char in host for char in "/?#@\\"):
            raise ValueError("host must be a hostname or IP address, not a URL")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if not LOCAL_HOST.fullmatch(host) or ".." in host:
                raise ValueError("invalid local hostname") from None
        else:
            if not (address.is_private or address.is_link_local):
                raise ValueError("host must be a private or link-local address")
            if address.is_loopback or address.is_multicast or address.is_unspecified:
                raise ValueError("loopback, multicast, and unspecified targets are forbidden")
        return host

    @field_validator("custom_ca_path")
    @classmethod
    def validate_ca_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        # The manifest names a Linux container mount, independent of the validation host.
        path = PurePosixPath(value)
        if (
            PurePosixPath("/app/certs") not in path.parents
            or ".." in path.parts
            or value.endswith(("/", "/."))
            or any(char in value for char in ("\\", ":", "\x00"))
        ):
            raise ValueError("custom_ca_path must be an absolute path under /app/certs")
        return str(path)

    @field_validator("allowed_switches")
    @classmethod
    def validate_switch_allowlist(cls, value: list[int]) -> list[int]:
        if any(channel < 0 or channel > 31 for channel in value):
            raise ValueError("allowed switch channels must be between 0 and 31")
        if len(value) != len(set(value)):
            raise ValueError("allowed switch channels must be unique")
        return sorted(value)

    @model_validator(mode="after")
    def validate_tls(self) -> DeviceConfig:
        if self.scheme == "https" and self.port == 80:
            self.port = 443
        if self.scheme == "https" and self.port != 443:
            raise ValueError("HTTPS WebSocket transport requires port 443")
        if self.scheme == "http" and self.port == 443:
            raise ValueError("port 443 requires HTTPS")
        if self.scheme == "http" and self.custom_ca_path:
            raise ValueError("custom_ca_path requires HTTPS")
        return self

    @property
    def password_value(self) -> str | None:
        return self.password.get_secret_value() if self.password else None
