from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
import uuid


class StateStore:
    def __init__(self, path: str | None = None) -> None:
        self.path = Path(path or os.getenv("PIPHI_NUT_STATE_PATH", "./data/nut-state.json"))

    def load(self) -> dict[str, Any]:
        try:
            if os.name == "nt":
                from .windows_private import read_private

                text = read_private(self.path)
                if text is None:
                    return {}
            else:
                text = self.path.read_text(encoding="utf-8")
            value = json.loads(text)
            return value if isinstance(value, dict) else {}
        except (FileNotFoundError, UnicodeError, json.JSONDecodeError):
            return {}

    def save(self, value: dict[str, Any]) -> None:
        text = json.dumps(value, sort_keys=True, separators=(",", ":"))
        if os.name == "nt":
            from .windows_private import write_private

            write_private(self.path, text)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def delete(self, config_id: str) -> None:
        value = self.load()
        if config_id in value:
            del value[config_id]
            self.save(value)
