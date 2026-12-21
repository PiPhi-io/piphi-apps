from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from pydantic import Field, field_validator, model_validator
from piphi_runtime_kit_python import RuntimeConfig, RuntimeConfigSnapshot


def canonical_config(data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    data = data.copy()
    for alias, key in (("configId", "config_id"), ("containerId", "container_id"),
                       ("integrationId", "integration_id"), ("deviceId", "device_id")):
        if alias in data:
            if key in data and data[key] != data[alias]:
                raise HTTPException(403, "conflicting config aliases")
            data[key] = data.pop(alias)
    if "id" in data and data.get("config_id") not in (None, data["id"]):
        raise HTTPException(403, "conflicting config ids")
    return data


class DeviceConfig(RuntimeConfig):
    _canonical = model_validator(mode="before")(canonical_config)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    elevation_m: int = Field(ge=-500, le=9000)
    timezone: str = "UTC"
    alias: str | None = None
    poll_interval_seconds: int = Field(default=10800, ge=10800, le=86400)

    @field_validator("latitude", "longitude")
    @classmethod
    def finite_coordinate(cls, value: float) -> float:
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError("coordinate must be finite")
        return round(value, 4)


class ForecastSnapshot(RuntimeConfigSnapshot):
    _canonical = model_validator(mode="before")(canonical_config)
    configs: list[DeviceConfig] = Field(default_factory=list)
