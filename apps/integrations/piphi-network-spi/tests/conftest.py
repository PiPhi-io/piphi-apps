from __future__ import annotations

import os

import pytest


@pytest.fixture
def synthetic_backend(monkeypatch):
    from piphi_network_spi import sensors, state
    from piphi_network_spi.routes import commands, discovery

    def read(config):
        if config.adapter != "mock" or os.getenv("PIPHI_ALLOW_MOCK_HARDWARE") != "true":
            raise RuntimeError("Mock hardware is disabled")
        return {"connected": True, "sensor_model": config.sensor_model, "temperature_c": 21.5}

    def discover(config):
        read(config)
        return [{"id": "fixture", "device_id": "fixture", "name": "Fixture", "adapter": config.adapter}]

    monkeypatch.setattr(sensors, "require_backend", lambda: None)
    monkeypatch.setattr(state, "read_state", read)
    monkeypatch.setattr(commands, "read_state", read)
    monkeypatch.setattr(discovery, "discover_devices", discover)
    return read

os.environ.setdefault(
    "PIPHI_AUTOMATION_LEDGER_PATH",
    f"/tmp/piphi-spi-automation-actions-{os.getpid()}.sqlite3",
)
