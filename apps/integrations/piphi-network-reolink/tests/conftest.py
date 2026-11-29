from __future__ import annotations

import pytest

from piphi_network_reolink import state
from piphi_network_reolink.persistence import InventoryStore
from piphi_network_reolink.push import BoundedPushQueue


@pytest.fixture(autouse=True)
def allow_test_runtime_auth(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    monkeypatch.setenv("PIPHI_ENV", "development")
    monkeypatch.setattr(state.runtime_data, "client_connector", state.ReolinkClient.connect)
    monkeypatch.setattr(
        state.runtime_data, "inventory_store", InventoryStore(tmp_path / "inventory.json")
    )
    monkeypatch.setattr(state.runtime_data, "push_queue", BoundedPushQueue(maxsize=8))
    state.runtime_data.subscriptions.clear()
    state.runtime_data.push_sequence = 0
