from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_persistence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "bermuda-test")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "bermuda-test-token")
    monkeypatch.setenv("PIPHI_BERMUDA_STATE_PATH", str(tmp_path / "state.json"))
