import socket
from importlib import import_module

import pytest
from fastapi.testclient import TestClient

import release_provider_peer as peer
from piphi_network_thinqconnect.app import app
from piphi_network_thinqconnect.contract.config import routes
from piphi_network_thinqconnect.lib.client import ThinQApiClient
from piphi_network_thinqconnect.lib.store import credential_store, registry
from scripts import qualify_release_image as lab


def test_release_refresh_scope_across_reconfigured_lifespans(monkeypatch, tmp_path, capsys):
    command = import_module("piphi_network_thinqconnect.contract.command.router")
    monkeypatch.setenv("PIPHI_CONTAINER_ID", lab.CONTAINER_ID)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", lab.INTERNAL_TOKEN)
    monkeypatch.setattr(ThinQApiClient, "_api", peer.sdk_session)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args: pytest.fail("unexpected DNS lookup"))
    monkeypatch.setattr(routes, "schedule_telemetry_delivery", lambda **kw: None)
    monkeypatch.setattr(routes, "schedule_event_send", lambda **kw: None)
    monkeypatch.setattr(routes, "start_device_poll_task", lambda **kw: None)
    headers = dict(lab.build_runtime_auth_headers(container_id=lab.CONTAINER_ID, internal_token=lab.INTERNAL_TOKEN))
    refreshes = []

    def request(container, path, *, method="GET", headers=None, payload=None, expected=200):
        response = client.request(method, path, headers=headers, json=payload)
        assert response.status_code == expected, response.text
        body = response.json()
        if path == "/command" and payload["command"] == "refresh":
            refreshes.append((headers["X-PiPhi-Idempotency-Key"], response.status_code, body.get("replayed")))
        return body

    monkeypatch.setattr(lab, "request", request)
    account = None
    for _ in range(2):
        # Reopen only the durable ledger; the next config gets a new generation.
        store = command.SQLiteAutomationIdempotencyStore(tmp_path / "actions.sqlite3")
        monkeypatch.setattr(command.automation_registry, "idempotency_store", store)
        try:
            # Windows asyncio creates a loopback socketpair when the portal starts.
            with TestClient(app) as client, monkeypatch.context() as guard:
                guard.setattr(socket.socket, "connect", lambda *args: pytest.fail("unexpected connection"))
                account = lab.assert_runtime("asgi", headers, previous_account=account)
            trace = capsys.readouterr().out
            lab.check_peer_trace(trace)
            assert trace.count("THINQ_LAB list,status,profile") == 2  # config + one fresh read
        finally:
            registry.entries.clear()
            registry.state_snapshots.clear()
            registry.recent_events.clear()
            credential_store.clear()

    assert refreshes == [
        ("lab-refresh", 200, False), ("lab-refresh", 200, True),
        ("lab-refresh", 409, None),
        ("lab-refresh-new", 200, False), ("lab-refresh-new", 200, True),
    ]
