from __future__ import annotations

import json
import os
from hashlib import sha256
from pathlib import Path
from typing import Any

from .runtime_auth import scoped_json
from .schemas import DeviceConfig
from .solaredge_client import SolarEdgeAuthenticationError

SCHEMA_VERSION = 1


def _digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def _identity(config: DeviceConfig) -> tuple[str | None, str, int]:
    return config.container_id, config.config_id or config.id, config.site_id


def saved_id(row: dict[str, Any]) -> str:
    if "config_id" in row and "configId" in row and row["config_id"] != row["configId"]:
        raise ValueError("Conflicting saved configuration identifiers")
    return row.get("config_id") or row.get("configId") or row.get("id")


class ConfigStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def _read(self, container: str) -> dict[str, Any]:
        if not self.path.exists():
            return {"schema_version": SCHEMA_VERSION, "configs": [], "spent_refresh": []}
        payload = scoped_json(self.path.read_bytes(), container)
        if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("Unsupported SolarEdge persistence schema")
        configs = payload.get("configs")
        if not isinstance(configs, list) or not all(isinstance(item, dict) for item in configs):
            raise ValueError("Malformed SolarEdge persisted configurations")
        if any("container_id" not in item and "containerId" not in item for item in configs):
            raise ValueError("Unscoped SolarEdge persisted configuration")
        for identifiers, kind in (
            ([saved_id(row) for row in configs], str),
            ([row.get("site_id") for row in configs], int),
            ([row.get("refresh_token") for row in configs], str),
        ):
            if any(type(key) is not kind or not key for key in identifiers) or len(set(identifiers)) != len(configs):
                raise ValueError("Ambiguous saved SolarEdge grant ownership")
        spent = payload.setdefault("spent_refresh", [])
        if not isinstance(spent, list) or not all(isinstance(item, str) and len(item) == 64 for item in spent):
            raise ValueError("Malformed SolarEdge rotation history")
        return payload

    def load(self, *, container: str) -> list[dict[str, Any]]:
        return self._read(container)["configs"]

    def check_grant(self, config: DeviceConfig, *, reserve: bool = False) -> None:
        """Serialize with the service lock. Mark a one-use token before sending it."""
        if not config.container_id:
            raise SolarEdgeAuthenticationError("Missing SolarEdge grant scope.")
        payload = self._read(config.container_id)
        digest = _digest(config.secret_refresh_token())
        if digest in payload["spent_refresh"]:
            raise SolarEdgeAuthenticationError("SolarEdge grant was already used; reauthorize.")
        matches = [row for row in payload["configs"] if row.get("refresh_token") == config.secret_refresh_token()]
        if any(row["site_id"] == config.site_id and saved_id(row) != (config.config_id or config.id)
               for row in payload["configs"]):
            raise SolarEdgeAuthenticationError("SolarEdge site belongs to a different configuration.")
        if len(matches) > 1 or (matches and _identity(DeviceConfig.model_validate(matches[0])) != _identity(config)):
            raise SolarEdgeAuthenticationError("Ambiguous SolarEdge grant ownership.")
        if reserve:
            payload["spent_refresh"].append(digest)
            self._write(payload)

    def commit_rotation(self, previous: DeviceConfig, rotated: DeviceConfig) -> bool:
        """Update a saved grant in place, even mid-restore, without truncating other sites."""
        if not previous.container_id or _identity(previous) != _identity(rotated):
            raise SolarEdgeAuthenticationError("Invalid SolarEdge rotation scope.")
        payload = self._read(previous.container_id)
        if _digest(previous.secret_refresh_token()) not in payload["spent_refresh"]:
            raise SolarEdgeAuthenticationError("Unexpected SolarEdge rotation.")
        if _digest(rotated.secret_refresh_token()) in payload["spent_refresh"] or any(
            row.get("refresh_token") == rotated.secret_refresh_token() for row in payload["configs"]
        ):
            raise SolarEdgeAuthenticationError("Reused SolarEdge grant.")
        for row in payload["configs"]:
            if row.get("refresh_token") == previous.secret_refresh_token():
                if _identity(DeviceConfig.model_validate(row)) != _identity(previous):
                    raise SolarEdgeAuthenticationError("Invalid SolarEdge rotation owner.")
                row.update(access_token=rotated.secret_access_token(), refresh_token=rotated.secret_refresh_token(),
                           token_expires_at=rotated.token_expires_at.isoformat())
                self._write(payload)
                return True
        # A replacement is private to the candidate until its first valid
        # observation. Never replace another session by site ID alone.
        return False

    def save(self, configs: list[dict[str, Any]], *, container: str) -> None:
        payload = self._read(container)
        # A delayed configuration sync must not resurrect a replaced or revoked grant.
        retained = {_digest(row["refresh_token"]) for row in configs}
        retired = {_digest(row["refresh_token"]) for row in payload["configs"]} - retained
        payload["spent_refresh"] = sorted(set(payload["spent_refresh"]) | retired)
        payload["configs"] = configs
        self._write(payload)

    def _write(self, payload: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.path.parent, 0o700)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        descriptor = os.open(temporary, flags, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, separators=(",", ":"), sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            temporary.replace(self.path)
        except Exception:
            try:
                temporary.unlink(missing_ok=True)
            finally:
                raise

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)
