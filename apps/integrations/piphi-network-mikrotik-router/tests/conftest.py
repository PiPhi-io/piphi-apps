from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


def pytest_configure(config: pytest.Config) -> None:
    # state.py opens SQLite during collection, before fixtures run.
    directory = TemporaryDirectory(prefix="mikrotik-tests-")
    config.add_cleanup(directory.cleanup)
    env = pytest.MonkeyPatch()
    config.add_cleanup(env.undo)
    env.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(Path(directory.name) / "ledger.sqlite3"))


@pytest.fixture(autouse=True)
def provision_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "owned")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
