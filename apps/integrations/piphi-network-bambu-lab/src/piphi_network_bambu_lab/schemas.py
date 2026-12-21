from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network

from piphi_runtime_kit_python import RuntimeConfig
from pydantic import SecretStr, field_validator, model_validator

PRIVATE_LAN_RANGES = (
    IPv4Network("10.0.0.0/8"),
    IPv4Network("172.16.0.0/12"),
    IPv4Network("192.168.0.0/16"),
)
SUPPORTED_MODELS = ("A1", "A1 mini", "P1P", "P1S", "X1", "X1 Carbon", "X1E")


def check_legacy_selection(data: object) -> None:
    # RuntimeConfig permits extras. Never coerce a legacy selector to a bool.
    if isinstance(data, dict):
        for key, value in data.items():
            if key in ("simulation_mode", "simulationMode") and value is not False:
                raise ValueError("simulation_mode is not supported")
            check_legacy_selection(value)
    elif isinstance(data, list):
        for item in data:
            check_legacy_selection(item)


class DeviceConfig(RuntimeConfig):
    host: str | None = None
    alias: str | None = None
    serial: str | None = None
    model: str | None = None
    access_code: SecretStr | None = None
    developer_mode_acknowledged: bool = False

    @model_validator(mode="before")
    @classmethod
    def reject_simulator(cls, data: object) -> object:
        check_legacy_selection(data)
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if k not in ("simulation_mode", "simulationMode")}
        return data

    @field_validator("host")
    @classmethod
    def validate_lan_ip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            address = IPv4Address(value.strip())
        except ValueError as exc:
            raise ValueError("host must be a private LAN IPv4 address") from exc
        if not any(address in network for network in PRIVATE_LAN_RANGES):
            raise ValueError("host must be a private LAN IPv4 address")
        return str(address)

    @field_validator("serial")
    @classmethod
    def validate_serial(cls, value: str | None) -> str | None:
        if value is None:
            return None
        serial = value.strip().upper()
        if not 8 <= len(serial) <= 32 or not serial.isascii() or not serial.isalnum():
            raise ValueError("invalid printer serial")
        return serial

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str | None) -> str | None:
        if value is None:
            return None
        model = value.strip()
        if model not in SUPPORTED_MODELS:
            raise ValueError("unsupported printer model")
        return model

    @model_validator(mode="after")
    def validate_printer(self) -> DeviceConfig:
        if not self.host or not self.serial or not self.model or self.access_code is None:
            raise ValueError("real printer requires host, serial, model, and LAN access code")
        if not 8 <= len(self.access_code.get_secret_value()) <= 64:
            raise ValueError("LAN access code must be 8-64 characters")
        if not self.developer_mode_acknowledged:
            raise ValueError("Developer Mode acknowledgement is required")
        return self
