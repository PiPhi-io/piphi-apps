from __future__ import annotations

import os

import pytest

os.environ.setdefault("PIPHI_ENV", "development")
os.environ.setdefault("PIPHI_ALLOW_UNAUTHENTICATED", "true")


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
