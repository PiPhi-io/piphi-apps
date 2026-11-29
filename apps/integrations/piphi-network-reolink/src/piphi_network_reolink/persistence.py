from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .security import redact


class InventoryStore:
    """Atomic, secret-free last-good inventory persistence."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, dict[str, Any]]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError, TypeError):
            return {}
        if payload.get("schema_version") != 1 or not isinstance(payload.get("entries"), dict):
            return {}
        return payload["entries"]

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
