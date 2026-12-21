from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Literal

from piphi_runtime_kit_python import RuntimeConfig
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator

SAFE_SERVICE_CONTROLS = frozenset({"collectd", "node_exporter", "telegraf"})
CRITICAL_SERVICE_MARKERS = (
    "api",
    "auth",
    "carp",
    "dhcp",
    "dns",
    "filter",
    "firewall",
    "gateway",
    "haproxy",
    "ipsec",
    "kea",
    "openvpn",
    "php-fpm",
    "radius",
    "route",
    "routing",
    "sshd",
    "unbound",
    "vpn",
    "web",
    "wireguard",
)


def classify_service_control(service_name: str) -> str:
    normalized = service_name.strip().casefold()
    if any(marker in normalized for marker in CRITICAL_SERVICE_MARKERS):
        return "critical-denied"
    if normalized in SAFE_SERVICE_CONTROLS:
        return "low-risk-observability"
    return "unclassified-denied"


class WakeOnLanTarget(BaseModel):
    """A named, immutable Wake-on-LAN destination exposed to automations."""

    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    label: str
    interface: str
    mac_addr: str

    @field_validator("label", "interface", "mac_addr")
    @classmethod
    def normalize_value(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("value must not be empty")
        return normalized

    @field_validator("mac_addr")
    @classmethod
    def validate_mac(cls, value: str) -> str:
        normalized = value.replace("-", ":").lower()
        parts = normalized.split(":")
        if len(parts) != 6 or any(
            len(part) != 2 or any(char not in "0123456789abcdef" for char in part)
            for part in parts
        ):
            raise ValueError("mac_addr must be a six-byte MAC address")
        return normalized


class DeviceConfig(RuntimeConfig):
    """Connection settings for one pfSense firewall."""

    host: str = ""
    api_key: SecretStr = SecretStr("")
    alias: str | None = "pfSense Firewall"
    port: int = Field(default=443, ge=1, le=65535)
    scheme: Literal["https", "http"] = "https"
    verify_tls: bool = True
    allow_insecure_transport: bool = False
    ca_bundle_path: str | None = None
    poll_interval_seconds: int = Field(default=60, ge=30, le=3600)
    collect_dhcp_leases: bool = False
    collect_vpn_status: bool = False
    collect_client_inventory: bool = False
    collect_security_logs: bool = False
    collect_certificates: bool = False
    collect_ha_status: bool = False
    enable_diagnostic_ping: bool = False
    allowed_ping_hosts: list[str] = Field(default_factory=list)
    enable_service_restart: bool = False
    enable_service_start: bool = False
    allowed_services: list[str] = Field(default_factory=list)
    enable_wake_on_lan: bool = False
    wake_on_lan_targets: list[WakeOnLanTarget] = Field(default_factory=list)

    def reject_simulation(self) -> None:
        # RuntimeConfig preserves extra fields, including restored Core settings.
        extra = self.model_extra or {}
        for source in (extra, extra.get("settings")):
            if not isinstance(source, Mapping):
                continue
            for key in ("simulation_mode", "simulationMode"):
                selection = str(source.get(key, False)).strip().lower()
                if selection not in {"false", "0", "off", "no"}:
                    raise ValueError("simulation_mode is not supported")

    @field_validator("host")
    @classmethod
    def normalize_host(cls, value: str) -> str:
        normalized = value.strip().rstrip("/")
        if "/" in normalized or "://" in normalized:
            raise ValueError("host must be a hostname or IP address, not a URL")
        return normalized

    @field_validator("ca_bundle_path")
    @classmethod
    def normalize_ca_bundle(cls, value: str | None) -> str | None:
        normalized = value.strip() if value else None
        return normalized or None

    @field_validator("allowed_ping_hosts", "allowed_services")
    @classmethod
    def normalize_allowlist(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for value in values:
            item = value.strip()
            key = item.casefold()
            if item and key not in seen:
                normalized.append(item)
                seen.add(key)
        return normalized

    @model_validator(mode="after")
    def validate_transport_security(self) -> DeviceConfig:
        self.reject_simulation()
        if not self.host:
            raise ValueError("host is required")
        if not self.secret_api_key().strip():
            raise ValueError("api_key is required")
        if self.scheme == "http" and self.verify_tls:
            raise ValueError("verify_tls must be false when scheme is http")
        if self.ca_bundle_path and not self.verify_tls:
            raise ValueError("ca_bundle_path requires verify_tls=true")
        if (
            self.scheme == "http" or not self.verify_tls
        ) and not self.allow_insecure_transport:
            raise ValueError(
                "allow_insecure_transport must be explicitly enabled for lab-only insecure transport"
            )
        if (self.scheme == "http" or not self.verify_tls) and os.getenv(
            "PIPHI_PFSENSE_LAB_ALLOW_INSECURE"
        ) != "true":
            raise ValueError(
                "insecure transport is disabled by the deployment; set the lab-only environment gate"
            )
        if self.ca_bundle_path and not _approved_ca_path(self.ca_bundle_path):
            raise ValueError(
                "ca_bundle_path must use an approved read-only certificate mount"
            )
        if self.enable_diagnostic_ping and not self.allowed_ping_hosts:
            raise ValueError(
                "allowed_ping_hosts must not be empty when diagnostic ping is enabled"
            )
        if (
            self.enable_service_restart or self.enable_service_start
        ) and not self.allowed_services:
            raise ValueError(
                "allowed_services must not be empty when service control is enabled"
            )
        denied_services = [
            service
            for service in self.allowed_services
            if classify_service_control(service) != "low-risk-observability"
        ]
        if denied_services:
            raise ValueError(
                "allowed_services contains critical or unclassified services; "
                "only explicitly classified observability agents are permitted"
            )
        if self.enable_wake_on_lan and not self.wake_on_lan_targets:
            raise ValueError(
                "wake_on_lan_targets must not be empty when Wake-on-LAN is enabled"
            )
        target_ids = [target.id.casefold() for target in self.wake_on_lan_targets]
        if len(target_ids) != len(set(target_ids)):
            raise ValueError("wake_on_lan_targets IDs must be unique")
        return self

    @property
    def base_url(self) -> str:
        default_port = 443 if self.scheme == "https" else 80
        suffix = "" if self.port == default_port else f":{self.port}"
        return f"{self.scheme}://{self.host}{suffix}"

    def secret_api_key(self) -> str:
        return self.api_key.get_secret_value()

    @property
    def read_only(self) -> bool:
        return not any(
            (
                self.enable_diagnostic_ping,
                self.enable_service_restart,
                self.enable_service_start,
                self.enable_wake_on_lan,
            )
        )


def _approved_ca_path(value: str) -> bool:
    path = PurePosixPath(value)
    if not path.is_absolute() or ".." in path.parts:
        return False
    return any(
        path != root and path.is_relative_to(root)
        for root in (PurePosixPath("/etc/ssl/certs"), PurePosixPath("/run/secrets"))
    )
