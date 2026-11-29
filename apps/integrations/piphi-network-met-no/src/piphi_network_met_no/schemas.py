from __future__ import annotations

from pydantic import Field, field_validator
from piphi_runtime_kit_python import RuntimeConfig


class DeviceConfig(RuntimeConfig):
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
