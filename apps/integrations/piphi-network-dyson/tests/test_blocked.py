import socket

import pytest
from fastapi.testclient import TestClient

from piphi_network_dyson.main import app
from piphi_network_dyson.state import registry, runtime


@pytest.fixture
def client(monkeypatch):
    def block_outbound(*args, **kwargs):
        pytest.fail("Unexpected outbound network call")

    connect = socket.socket.connect

    def loopback_only(sock, address):
        # Windows asyncio implements its internal socketpair over loopback.
        if not isinstance(address, tuple) or address[0] not in {"127.0.0.1", "::1"}:
            block_outbound()
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    monkeypatch.setattr(socket.socket, "connect_ex", block_outbound)
    monkeypatch.setattr(socket, "getaddrinfo", block_outbound)
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", "managed")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "lab-token")
    monkeypatch.setattr(runtime.auth, "container_id", "lab")
    monkeypatch.setattr(runtime.auth, "internal_token", "lab-token")
    return TestClient(app, headers={"X-Container-Id": "lab", "X-PiPhi-Integration-Token": "lab-token"})


def test_no_appliance_or_setup_advertised(client):
    assert client.post("/discover", json={"inputs": {"host": "peer.invalid"}}).json()["devices"] == []
    assert client.get("/entities").json() == {"entities": [], "commands": {}, "capabilities": {}}
    assert client.get("/ui-config").json()["schema"]["properties"] == {}
    assert client.get("/health").json()["metadata"]["device_ready"] is False
    assert client.get("/diagnostics").json()["diagnostics"]["device_ready"] is False
    assert client.get("/state").json()["summary"]["device_ready"] is False
    assert client.get("/state?refresh=true").status_code == 501


@pytest.mark.parametrize("path,body", [
    ("/config", {"id": "new", "host": "peer.invalid"}),
    ("/config/sync", {"container_id": "lab", "configs": [{"id": "new", "host": "peer.invalid"}],
                      "deleted_config_ids": ["old"]}),
    ("/command", {"command": "refresh", "target": {"device_id": "old"}}),
    ("/command", {"capability_id": "refresh"}),
])
def test_unsupported_requests_are_atomic(client, path, body):
    registry.set("old", {"config_id": "old", "device_id": "old"})
    before = list(registry.recent_events)
    try:
        response = client.post(path, json=body)
        assert response.status_code == 501
        assert response.json()["detail"]["error"] == "dyson_transport_unavailable"
        assert registry.ids() == ["old"]
        assert list(registry.recent_events) == before
    finally:
        registry.remove("old")
        registry.remove("new")


@pytest.mark.parametrize("path,body", [
    ("/deconfigure", {"configId": "old"}),
    ("/deconfigure", {"config": {"id": "old", "config_id": "old", "device_id": "other"}}),
    ("/deconfigure", {"config": {"configId": "old"}}),
    ("/deconfigure/old", {}),
    ("/config/sync", {"container_id": "lab", "configs": [], "deleted_config_ids": ["old"]}),
])
def test_removal_requires_authority_and_is_idempotent(client, path, body):
    registry.set("old", {"config_id": "old", "device_id": "old"})
    try:
        for headers in [
            {"X-PiPhi-Integration-Token": "wrong"},
            {"X-Container-Id": "other"},
            {"X-PiPhi-Integration-Token": ""},
            {"X-Container-Id": ""},
        ]:
            assert client.post(path, json=body, headers=headers).status_code == 401
            assert registry.get("old") is not None
        for _ in range(2):
            assert client.post(path, json=body).status_code == 200
            assert registry.get("old") is None
    finally:
        registry.remove("old")


@pytest.mark.parametrize("path,body", [
    ("/deconfigure", {"config_id": "old", "config": {"configId": "other"}}),
    ("/deconfigure", {"config": {"id": "old", "config_id": "other"}}),
    ("/deconfigure", {"id": "other", "configId": "old"}),
    ("/deconfigure", {"config_id": "old", "config": None}),
    ("/deconfigure/old", {"config": {"id": "other"}}),
])
def test_ambiguous_removal_is_rejected_after_auth(client, path, body):
    registry.set("old", {"config_id": "old"})
    try:
        assert client.post(path, json=body, headers={"X-Container-Id": ""}).status_code == 401
        assert client.post(path, json=body).status_code == 400
        assert registry.ids() == ["old"]
    finally:
        registry.remove("old")


@pytest.mark.parametrize("path,body", [
    ("/deconfigure", {"config_id": "old"}),
    ("/deconfigure/old", {}),
    ("/config/sync", {"container_id": "lab", "configs": []}),
])
@pytest.mark.parametrize("scope,token", [("", ""), ("", "lab-token"), ("lab", "")])
def test_manual_removal_requires_trusted_scope_and_token(client, monkeypatch, path, body, scope, token):
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", "manual")
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
    monkeypatch.setattr(runtime.auth, "container_id", scope)
    monkeypatch.setattr(runtime.auth, "internal_token", token)
    registry.set("old", {"config_id": "old"})
    try:
        assert client.post(path, json=body).status_code == 401
        assert registry.ids() == ["old"]
    finally:
        registry.remove("old")
