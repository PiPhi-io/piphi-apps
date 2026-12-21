from __future__ import annotations

from piphi_runtime_kit_python import RuntimeConfig
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema


class DeviceConfig(RuntimeConfig):
    host: str = ""
    alias: str | None = None
    token: SecretStr = Field(default_factory=lambda: SecretStr(""), repr=False)
    base_url: str = ""
    poll_interval_seconds: int = Field(default=15, ge=5, le=3600)
    include_remote_servers: bool = True
    verify_tls: bool = True
    simulation_mode: SkipJsonSchema[bool] = Field(default=False, exclude=True)
    allow_mutating_actions: bool = False

    @field_validator("base_url", "host")
    @classmethod
    def normalize_location(cls, value: str) -> str:
        return value.strip().rstrip("/")

    @model_validator(mode="after")
    def require_live_credentials(self) -> DeviceConfig:
        if self.simulation_mode or any(
            location.strip().lower().startswith("simulator:")
            for location in (self.host, self.base_url)
        ):
            raise ValueError("Plex simulation is unavailable in production")
        if not self.token.get_secret_value().strip():
            raise ValueError("Plex token is required")
        return self


class ProviderResolveRequest(BaseModel):
    item_id: str
