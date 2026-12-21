from __future__ import annotations

import pytest

from piphi_network_ipp import state


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "ipp-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", "piphi-network-ipp")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-token")
    monkeypatch.setattr(state.runtime.auth, "container_id", "")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "")
    monkeypatch.setenv("PIPHI_IPP_STATE_PATH", str(tmp_path / "runtime.json"))
    monkeypatch.setattr(state, "_schedule_telemetry", lambda *_args: None)
    monkeypatch.setattr(state, "append_runtime_event", lambda event_type, device, payload=None: {"type": event_type, "payload": payload or {}})
    state.registry.entries.clear()
    state.registry.state_snapshots.clear()
    state.registry.recent_events.clear()
    state._entry_locks.clear()
    yield
    state.registry.entries.clear()
    state.registry.state_snapshots.clear()
    state.registry.recent_events.clear()
    state._entry_locks.clear()
