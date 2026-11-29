from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


class StateStore:
    def __init__(self, path: str | None = None) -> None:
        self.path = Path(path or os.getenv("PIPHI_NUT_STATE_PATH", "./data/nut-state.json"))

    def load(self) -> dict[str, Any]:
        try:
            value = json.loads(self.path.read_text())
            return value if isinstance(value, dict) else {}
        except (OSError, UnicodeError, json.JSONDecodeError):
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
