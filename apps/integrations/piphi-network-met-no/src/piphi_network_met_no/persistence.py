from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .scope import unique_fields


class RuntimeStore:
    def __init__(self, path: str) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"entries": {}}
        if self.path.stat().st_mode & 0o077:
            raise PermissionError("runtime state must not be group/world accessible")
        try:
            data = json.loads(self.path.read_text(), object_pairs_hook=unique_fields)
        except (ValueError, RecursionError):
            return {"entries": {}}
        return data if isinstance(data, dict) and isinstance(data.get("entries"), dict) else {"entries": {}}

    def save(self, entries: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.path.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump({"schema_version": 1, "entries": entries}, stream, separators=(",", ":"), sort_keys=True)
            stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, self.path)
