from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
import pytest_asyncio


@pytest.fixture(autouse=True)
def runtime_headers(monkeypatch):
    monkeypatch.delenv("PIPHI_INTEGRATION_ID", raising=False)
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "plex-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-runtime-token")
    return {"X-Container-Id": "plex-container", "X-PiPhi-Integration-Token": "test-runtime-token"}


def pytest_configure(config: pytest.Config) -> None:
    # state.py opens SQLite during collection, before fixtures run.
    directory = TemporaryDirectory(prefix="plex-tests-")
    config.add_cleanup(directory.cleanup)
    env = pytest.MonkeyPatch()
    config.add_cleanup(env.undo)
    env.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(Path(directory.name) / "ledger.sqlite3"))


@pytest_asyncio.fixture(autouse=True)
async def reset_runtime_state():
    from piphi_network_plex.state import plex_service, registry, runtime

    await plex_service.close()
    registry.entries.clear()
    registry.state_snapshots.clear()
    registry.recent_events.clear()
    runtime.process_state.background_tasks.clear()
    yield
    await plex_service.close()
    registry.entries.clear()
    registry.state_snapshots.clear()
    registry.recent_events.clear()
    runtime.process_state.background_tasks.clear()
