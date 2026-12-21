from __future__ import annotations

import pytest

from piphi_network_reolink import state
from piphi_network_reolink.persistence import InventoryStore
from piphi_network_reolink.push import BoundedPushQueue


@pytest.fixture(autouse=True)
def runtime_headers(monkeypatch, tmp_path):
    monkeypatch.delenv("PIPHI_INTEGRATION_ID", raising=False)
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "camera-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-secret")
    monkeypatch.setattr(state.runtime_data, "client_connector", state.ReolinkClient.connect)
    monkeypatch.setattr(
        state.runtime_data, "inventory_store", InventoryStore(tmp_path / "inventory.json")
    )
    monkeypatch.setattr(state.runtime_data, "push_queue", BoundedPushQueue(maxsize=8))
    state.runtime_data.subscriptions.clear()
    state.runtime_data.push_sequence = 0
    return {"X-Container-Id": "camera-container", "X-PiPhi-Integration-Token": "runtime-secret"}
