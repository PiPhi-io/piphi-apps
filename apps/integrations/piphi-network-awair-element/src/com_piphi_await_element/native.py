"""Loopback-only native entrypoint; the container entrypoint is unchanged."""

import os
import sys
from pathlib import Path


def configure_environment() -> int:
    """Resolve native settings before importing the runtime and its SDK."""
    # Chief's inbound credential must never become outbound Core authority.
    os.environ["PIPHI_AWAIR_NATIVE_PULL_ONLY"] = "true"
    raw_port = os.environ.get("PORT", "3665")
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise ValueError("PORT must be an integer between 1 and 65535") from exc
    if not 1 <= port <= 65535:
        raise ValueError("PORT must be an integer between 1 and 65535")
    if not os.environ.get("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip():
        raise ValueError("PIPHI_INTEGRATION_INTERNAL_TOKEN is required for native execution")
    if not os.environ.get("PIPHI_CONTAINER_ID", "").strip():
        raise ValueError("PIPHI_CONTAINER_ID is required for native execution")
    if os.environ.get("PIPHI_ALLOW_UNAUTHENTICATED", "").lower() == "true":
        raise ValueError("unauthenticated native execution is not supported")

    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
    state_dir = base / "PiPhi" / "awair-element"
    for name, filename in (
        ("PIPHI_AUTOMATION_LEDGER_PATH", "automation-actions.sqlite3"),
        ("PIPHI_CONFIG_SNAPSHOT_PATH", "configs.json"),
    ):
        if name not in os.environ:
            os.environ[name] = str(state_dir / filename)
        Path(os.environ[name]).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
    return port


def main() -> None:
    try:
        port = configure_environment()
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    import uvicorn

    from com_piphi_await_element.app import app

    uvicorn.run(app, host="127.0.0.1", port=port, loop="asyncio", http="h11")
