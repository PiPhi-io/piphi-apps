from __future__ import annotations

import hashlib
import json
from unittest.mock import AsyncMock

import pytest

from piphi_ble_gateway_sidecar import state
from piphi_ble_gateway_sidecar.scanner import NoopCapabilityAdapter


@pytest.fixture(autouse=True)
def reset_runtime_auth(monkeypatch):
    monkeypatch.setattr(state.runtime.auth, "container_id", "")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "")
    monkeypatch.setattr(state.runtime.process_state, "current_generation", None)
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "test-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    monkeypatch.delenv("PIPHI_BLE_CONSUMER_TOKEN_SHA256", raising=False)
    monkeypatch.setattr(state.gateway, "consumers", {})
    monkeypatch.setattr(state.gateway, "service_available", True)
    monkeypatch.setattr(state.gateway, "scanner_state", "stopped")
    monkeypatch.setattr(state.gateway, "scan_mode", None)
    monkeypatch.setattr(state.gateway, "_secret", b"s" * 32)
    monkeypatch.setattr(state.gateway, "_checkpoint", [])
    monkeypatch.setattr(state.gateway, "capability_adapter", NoopCapabilityAdapter())
    monkeypatch.setattr(state.gateway.scanner, "start", AsyncMock())
    monkeypatch.setattr(state.gateway.scanner, "stop", AsyncMock())
    state.registry.entries.clear()
    state.registry.state_snapshots.clear()
    state.registry.recent_events.clear()


@pytest.fixture
def provision_consumers(monkeypatch):
    def provision(*handles, allow_active=False, **tokens):
        digests = {key: {
            "token_sha256": hashlib.sha256(value.encode()).hexdigest(),
            "device_handles": handles, "allow_active": allow_active,
        } for key, value in tokens.items()}
        monkeypatch.setenv("PIPHI_BLE_CONSUMER_TOKEN_SHA256", json.dumps(digests))

    return provision
