from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


class RuntimeStore:
    """Small atomic store for public config and last-good tariff state."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        if os.name == "nt":
            from .windows_private import read_private

            text = read_private(self.path)
            if text is None:
                return {"schema_version": 1, "entries": {}}
        else:
            if not self.path.exists():
                return {"schema_version": 1, "entries": {}}
            if self.path.stat().st_mode & 0o077:
                raise PermissionError(
                    "Octopus runtime state must not be group/world accessible"
                )
            text = self.path.read_text(encoding="utf-8")
        payload = json.loads(text)
        if (
            not isinstance(payload, dict)
            or payload.get("schema_version") != 1
            or not isinstance(payload.get("entries"), dict)
        ):
            raise ValueError("Invalid persisted Octopus runtime state")
        return payload

    def save(self, entries: dict[str, Any]) -> None:
        if os.name == "nt":
            from .windows_private import write_private

            write_private(
                self.path,
                json.dumps(
                    {"schema_version": 1, "entries": entries},
                    sort_keys=True,
                    separators=(",", ":"),
                ),
            )
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(
            prefix=f".{self.path.name}.", dir=self.path.parent
        )
        try:
            try:
                stream = os.fdopen(descriptor, "w", encoding="utf-8")
            except BaseException:
                os.close(descriptor)
                raise
            with stream:
                os.fchmod(stream.fileno(), 0o600)
                json.dump(
                    {"schema_version": 1, "entries": entries},
                    stream,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
