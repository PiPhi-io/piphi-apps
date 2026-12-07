from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


class RuntimeStore:
    def __init__(self, path: str) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        try:
            if os.name == "nt":
                from .windows_private import read_private

                text = read_private(self.path)
                if text is None:
                    return {"entries": {}}
            else:
                if not self.path.exists():
                    return {"entries": {}}
                if self.path.stat().st_mode & 0o077:
                    raise PermissionError("runtime state must not be group/world accessible")
                text = self.path.read_text()
            data = json.loads(text)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {"entries": {}}
        return data if isinstance(data, dict) and isinstance(data.get("entries"), dict) else {"entries": {}}

    def save(self, entries: dict[str, Any]) -> None:
        if os.name == "nt":
            from .windows_private import write_private

            write_private(self.path, json.dumps({"schema_version": 1, "entries": entries}, separators=(",", ":"), sort_keys=True))
            return
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.path.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump({"schema_version": 1, "entries": entries}, stream, separators=(",", ":"), sort_keys=True)
            stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, self.path)
