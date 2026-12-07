from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any


class AqaraConfigStore:
    """Private atomic storage for restart restoration of active configs."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, dict[str, Any]]:
        if os.name == "nt":
            from .windows_private import read_private

            text = read_private(self.path)
            if text is None:
                return {}
        else:
            if not self.path.exists():
                return {}
            if stat.S_IMODE(self.path.stat().st_mode) & 0o077:
                raise PermissionError(f"Refusing non-private Aqara state file: {self.path}")
            text = self.path.read_text(encoding="utf-8")
        payload = json.loads(text)
        configs = payload.get("configs") if isinstance(payload, dict) else None
        if not isinstance(configs, dict):
            raise ValueError("Aqara state file must contain a configs object")
        return {str(key): dict(value) for key, value in configs.items() if isinstance(value, dict)}

    def save(self, configs: dict[str, dict[str, Any]]) -> None:
        if os.name == "nt":
            from .windows_private import write_private

            write_private(
                self.path,
                json.dumps({"schema_version": 1, "configs": configs}, sort_keys=True, separators=(",", ":")),
            )
            return
        if self.path.exists() and stat.S_IMODE(self.path.stat().st_mode) & 0o077:
            raise PermissionError(f"Refusing non-private Aqara state file: {self.path}")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump({"schema_version": 1, "configs": configs}, stream, sort_keys=True, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)
