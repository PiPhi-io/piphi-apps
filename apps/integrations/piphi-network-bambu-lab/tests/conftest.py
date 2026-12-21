from __future__ import annotations

from typing import ClassVar

import pytest


@pytest.fixture(autouse=True)
def provision_test_runtime(monkeypatch):
    from piphi_network_bambu_lab import mqtt_client, state

    monkeypatch.setattr(mqtt_client, "_refresh_deadlines", {})
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "bambu")
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", "core-id")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    monkeypatch.setattr(state.runtime.auth, "container_id", "")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "")
    yield

    for session in list(state._sessions.values()):
        session.stop()
    state._sessions.clear()
    state._reports.clear()
    state.runtime_data.configs.clear()
    state.runtime_data.failures.clear()
    state.runtime_data.locks.clear()
    state.registry.entries.clear()
    state.registry.state_snapshots.clear()
    state.registry.recent_events.clear()


@pytest.fixture
def runtime_headers():
    return {"X-Container-Id": "bambu", "X-PiPhi-Integration-Token": "test-token"}


@pytest.fixture
def mock_mqtt(monkeypatch):
    from piphi_network_bambu_lab import state

    class FakeSession:
        instances: ClassVar[list[FakeSession]] = []

        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.connected = False
            self.stopped = False
            self.requests = 0
            self.instances.append(self)

        def start(self):
            self.connected = True

        def stop(self):
            self.stopped = True
            self.connected = False

        async def wait_ready(self):
            if not self.connected:
                raise ConnectionError("fake transport stopped")

        def request_full_status(self):
            self.requests += 1
            return self.connected

    monkeypatch.setattr(state, "PrinterMqttSession", FakeSession)
    return FakeSession
