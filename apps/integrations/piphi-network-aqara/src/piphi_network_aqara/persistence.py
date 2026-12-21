from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any


class AqaraConfigStore:
    """Private atomic storage for restart restoration of active configs."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.generation: int | None = None
        self.uncertain_refresh: set[str] = set()

    def load(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            self.generation = None
            self.uncertain_refresh.clear()
            return {}
        if stat.S_IMODE(self.path.stat().st_mode) & 0o077:
            raise PermissionError(f"Refusing non-private Aqara state file: {self.path}")
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        configs = payload.get("configs") if isinstance(payload, dict) else None
        if not isinstance(configs, dict):
            raise ValueError("Aqara state file must contain a configs object")
        if not all(isinstance(value, dict) for value in configs.values()):
            raise ValueError("Invalid Aqara config record")
        markers = payload.get("uncertain_refresh", [])
        if not isinstance(markers, list) or not all(
            isinstance(item, str) and len(item) == 64 and all(c in "0123456789abcdef" for c in item)
            for item in markers
        ):
            raise ValueError("Invalid Aqara refresh markers")
        self.uncertain_refresh = set(markers)
        self.generation = payload.get("generation")
        return configs

    def mark_generation(self, generation: int) -> None:
        configs = self.load()
        self.generation = generation
        self.save(configs)

    def put(self, config_id: str, config: dict[str, Any]) -> None:
        configs = self.load()
        configs[config_id] = config
        self.save(configs)

    def remove(self, config_id: str) -> bool:
        configs = self.load()
        if configs.pop(config_id, None) is None:
            return False
        self.save(configs)
        return True

    def save(self, configs: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, name = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".")
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                payload = {"schema_version": 1, "generation": self.generation, "configs": configs}
                if self.uncertain_refresh:
                    payload["uncertain_refresh"] = sorted(self.uncertain_refresh)
                json.dump(payload, stream, sort_keys=True, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            if os.name == "posix":
                directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)
        self.generation = None
        self.uncertain_refresh.clear()
