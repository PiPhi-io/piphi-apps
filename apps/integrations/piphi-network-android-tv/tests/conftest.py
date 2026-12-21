from __future__ import annotations

import pytest

from piphi_network_android_tv.state import runtime


@pytest.fixture(autouse=True)
def configured_runtime_auth(monkeypatch) -> None:
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "test-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    runtime.auth.update(container_id="test-container", internal_token="test-token")
