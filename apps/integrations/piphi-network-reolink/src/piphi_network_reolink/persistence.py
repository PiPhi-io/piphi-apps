from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from .runtime_auth import managed_credentials, scoped_json
from .security import redact
from .settings import INTEGRATION_ID


class InventoryStore:
    """Atomic, secret-free last-good inventory persistence."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, dict[str, Any]]:
        container, _, integration = managed_credentials()
        if not container:
            return {}
        try:
            payload = scoped_json(self.path.read_bytes(), container, integration)
        except (OSError, ValueError, RecursionError, HTTPException):
            return {}
        if not isinstance(payload, dict) or payload.get("schema_version") != 1:
            return {}
        entries = payload.get("entries")
        if not isinstance(entries, dict) or any(
            not isinstance(entry, dict)
            or entry.get("container_id") != container
            or entry.get("integration_id", entry.get("integrationId", INTEGRATION_ID)) != integration
            or entry.get("config_id", key) != key
            or entry.get("configId", key) != key
            or entry.get("id", key) != key
            or not entry.get("device_id")
            for key, entry in entries.items()
        ):
            return {}
        return entries

    def save(self, entries: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        safe_entries = {
            config_id: redact(
                {
                    key: value
                    for key, value in entry.items()
                    if key
                    not in {
                        "config",
                        "next_poll_at",
                        "password",
                        "username",
                        "host",
                    }
                }
            )
            for config_id, entry in entries.items()
        }
        payload = {"schema_version": 1, "entries": safe_entries}
        descriptor, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".inventory-", text=True)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, sort_keys=True, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
