from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


def pytest_configure(config: pytest.Config) -> None:
    # state.py opens SQLite during collection, before fixtures run.
    directory = TemporaryDirectory(prefix="pfsense-tests-")
    config.add_cleanup(directory.cleanup)
    env = pytest.MonkeyPatch()
    config.add_cleanup(env.undo)
    env.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(Path(directory.name) / "ledger.sqlite3"))


@pytest.fixture
def runtime_headers(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "fake-runtime-token")
    return {"X-PiPhi-Integration-Token": "fake-runtime-token"}
