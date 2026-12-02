"""Restricted native pull-only launch; the existing container entrypoint stays intact."""
from __future__ import annotations

import os
import sys
from pathlib import Path

NATIVE_FLAG = "PIPHI_WASTE_NATIVE_PULL_ONLY"
NATIVE_ROUTES = frozenset({
    ("GET", "/health"), ("GET", "/diagnostics"), ("GET", "/contract"),
    ("GET", "/entities"), ("GET", "/state"), ("GET", "/ui-config"),
    ("POST", "/config"), ("POST", "/deconfigure"),
})


def pull_only() -> bool:
    return os.environ.get(NATIVE_FLAG, "").lower() == "true"


def configure_environment() -> int:
    # Validate before importing the SDK/runtime or creating any state.
    raw = os.environ.get("PORT", "4205")
    try:
        port = int(raw)
    except ValueError as exc:
        raise ValueError("PORT must be an integer between 1 and 65535") from exc
    if not 1 <= port <= 65535:
        raise ValueError("PORT must be an integer between 1 and 65535")
    if not os.environ.get("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip():
        raise ValueError("PIPHI_INTEGRATION_INTERNAL_TOKEN is required for native execution")
    if os.environ.get("PIPHI_ALLOW_UNAUTHENTICATED", "").lower() == "true":
        raise ValueError("unauthenticated native execution is not supported")
    os.environ[NATIVE_FLAG] = "true"
    os.environ["PIPHI_ENV"] = "production"
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    base = base / "PiPhi" / "waste-collection"
    for key, filename in (
        ("PIPHI_SCHEDULE_DB_PATH", "manual-schedules.sqlite3"),
        ("PIPHI_AUTOMATION_LEDGER_PATH", "automation-actions.sqlite3"),
        ("PIPHI_CONFIG_SNAPSHOT_PATH", "configs.json"),
    ):
        os.environ.setdefault(key, str(base / filename))
        Path(os.environ[key]).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
    return port


def main() -> None:
    try:
        port = configure_environment()
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    import uvicorn

    from .app import create_app

    uvicorn.run(create_app(), host="127.0.0.1", port=port, loop="asyncio", http="h11")
