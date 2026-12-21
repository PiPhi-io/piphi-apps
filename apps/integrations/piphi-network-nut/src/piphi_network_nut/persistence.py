from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from .runtime_auth import check_nested_scope, managed_credentials


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate state key")
    return result


class StateStore:
    def __init__(self, path: str | None = None) -> None:
        self.path = Path(path or os.getenv("PIPHI_NUT_STATE_PATH", "./data/nut-state.json"))

    def load(self) -> dict[str, Any]:
        try:
            value = json.loads(self.path.read_bytes(), object_pairs_hook=_unique_object)
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError, RecursionError):
            return {}

    def restore(self, config_id: str, container_id: str | None, server_id: str) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            expected, _ = managed_credentials()
            if container_id != expected:
                raise ValueError("Invalid runtime scope")
            data = json.loads(self.path.read_bytes(), object_pairs_hook=_unique_object)
            if not isinstance(data, dict):
                raise ValueError("Invalid state")
            if config_id not in data:
                return {}
            record = data[config_id]
            if not isinstance(record, dict) or not ("container_id" in record or "containerId" in record):
                raise ValueError("Unscoped baseline")
            check_nested_scope(record, expected)
            if record.get("server_id") != server_id:
                raise ValueError("Missing or mismatched UPS server identity")
            return record
        except (HTTPException, OSError, ValueError, RecursionError):
            logging.getLogger(__name__).warning("NUT baseline ignored: check runtime provisioning and saved scope")
            return {}

    def save(self, value: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value, sort_keys=True, separators=(",", ":")))
        temporary.chmod(0o600)
        temporary.replace(self.path)

    def delete(self, config_id: str) -> None:
        value = self.load()
        if config_id in value:
            del value[config_id]
            self.save(value)
