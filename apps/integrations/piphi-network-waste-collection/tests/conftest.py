from __future__ import annotations

import pytest


@pytest.fixture
def container_headers(monkeypatch):
    from piphi_runtime_testkit_python import build_runtime_headers

    monkeypatch.setenv("PIPHI_CONTAINER_ID", "test-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    monkeypatch.delenv("PIPHI_INTEGRATION_ID", raising=False)
    monkeypatch.delenv("PIPHI_WASTE_NATIVE_PULL_ONLY", raising=False)
    return build_runtime_headers(container_id="test-container", internal_token="test-token")


@pytest.fixture(autouse=True)
def isolated_runtime(tmp_path, monkeypatch):
    from piphi_network_waste_collection import state
    from piphi_network_waste_collection.persistence import ScheduleStore

    store = ScheduleStore(tmp_path / "schedules.sqlite3")
    state.set_store(store)
    yield
    for config_id in list(state.registry.ids()):
        state.registry.remove(config_id)
    state.set_store(None)
