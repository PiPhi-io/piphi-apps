from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def state_path() -> Path:
    return Path(os.getenv("PIPHI_ZIGBEE_STATE_PATH", "/var/lib/piphi/zigbee/configs.json"))


def verify_managed_storage() -> None:
    """Check the mounted directory as the runtime user, without touching saved entries."""
    if os.getenv("PIPHI_RUNTIME_MODE") != "managed":
        return
    path = state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".zigbee-write-") as probe:
            probe.write(b"ok")
            probe.flush()
        if path.exists():
            with path.open("rb") as saved:
                saved.read(1)
    except OSError as exc:
        raise RuntimeError(
            "zigbee.state_unwritable: managed state must be readable and writable by UID 10001. "
            "Back up and repair the original mount offline; restore verified data there before retrying."
        ) from exc


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, sort_keys=True, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def save_entries(entries: dict[str, dict[str, Any]]) -> None:
    _write_json(state_path(), entries)


def load_retired_ids() -> set[str]:
    try:
        raw = state_path().with_suffix(".retired.json").read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    ids = json.loads(raw)
    if not isinstance(ids, list) or not all(isinstance(item, str) and item for item in ids):
        raise ValueError("Invalid Zigbee retired configuration IDs")
    return set(ids)


def retire_config(config_id: str) -> None:
    _write_json(state_path().with_suffix(".retired.json"), sorted(load_retired_ids() | {config_id}))


def load_entries() -> dict[str, dict[str, Any]]:
    path = state_path()
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError("Persisted Zigbee configuration must be an object.")
    return {
        str(config_id): entry
        for config_id, entry in payload.items()
        if isinstance(entry, dict) and str(config_id).strip()
    }
