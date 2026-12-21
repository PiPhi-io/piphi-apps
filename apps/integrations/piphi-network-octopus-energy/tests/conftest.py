from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

# The SDK opens its ledger when state is imported, before fixtures run.
_collection = tempfile.TemporaryDirectory()
os.environ["PIPHI_AUTOMATION_LEDGER_PATH"] = str(Path(_collection.name) / "collection.sqlite3")
os.environ["PIPHI_CONTAINER_ID"] = "unit"
os.environ["PIPHI_INTEGRATION_ID"] = "ada2b3b4-1054-4c3f-a980-232335235231"


@pytest.fixture
def runtime_headers(monkeypatch):
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-only")
    return {"X-PiPhi-Integration-Token": "test-only", "X-Container-Id": "unit"}


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from piphi_network_octopus_energy import state

    monkeypatch.setenv("PIPHI_CONTAINER_ID", "unit")
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kwargs: None)
    monkeypatch.setattr(state.automations, "idempotency_store", state.RefreshLedger(tmp_path / "actions.sqlite3"))
    monkeypatch.setenv("PIPHI_OCTOPUS_STATE_PATH", str(tmp_path / "runtime.json"))
    monkeypatch.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(tmp_path / "actions.sqlite3"))
    for config_id in list(state.registry.ids()):
        state.registry.remove(config_id)
    yield
    for config_id in list(state.registry.ids()):
        state.registry.remove(config_id)
