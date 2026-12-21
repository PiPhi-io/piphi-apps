from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Duplicate persisted field")
    return values


class RuntimeStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"schema_version": 1, "entries": {}}
        if self.path.stat().st_mode & 0o077:
            raise PermissionError("IPP runtime state must not be group/world accessible")
        try:
            payload = json.loads(self.path.read_text(), object_pairs_hook=_unique_fields)
            if not isinstance(payload, dict) or payload.get("schema_version") != 1 or not isinstance(payload.get("entries"), dict):
                raise ValueError("Invalid persisted IPP runtime state")
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            self._quarantine_corrupt()
            return {"schema_version": 1, "entries": {}}
        return payload

    def _quarantine_corrupt(self) -> Path:
        destination = self.path.with_name(f"{self.path.name}.corrupt")
        suffix = 0
        while destination.exists():
            suffix += 1
            destination = self.path.with_name(f"{self.path.name}.corrupt.{suffix}")
        os.replace(self.path, destination)
        return destination

    def save(self, entries: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as stream:
                json.dump({"schema_version": 1, "entries": entries}, stream, sort_keys=True, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
