import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException
from piphi_runtime_kit_python import RuntimeConfigSnapshot

from piphi_ble_gateway_sidecar import lifecycle, state
from piphi_ble_gateway_sidecar.main import app

pytestmark = pytest.mark.anyio
TOKEN = "X-PiPhi-Integration-Token"
SCOPE = "X-Container-Id"
PAIR = [(TOKEN, "test-token"), (SCOPE, "test-container")]


@pytest.fixture
async def client():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.mark.parametrize("missing", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN", "both"])
@pytest.mark.parametrize("path", ["/config", "/config/sync"])
async def test_no_first_writer(client, monkeypatch, missing, path):
    for key in ("PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"):
        if missing in (key, "both"):
            monkeypatch.delenv(key, raising=False)
    body = {"id": "gateway", "container_id": "test-container"}
    if path.endswith("sync"):
        body = {"container_id": "test-container", "configs": [body]}
    response = await client.post(path, headers=PAIR, json=body)
    assert response.status_code == 503
    assert not state.registry.ids()
    assert not state.runtime.auth.container_id and not state.runtime.auth.internal_token
    assert (await client.get("/entities", headers=PAIR)).status_code == 503


@pytest.mark.parametrize("headers", [
    [], PAIR[:1], PAIR[1:], [(TOKEN, "wrong"), PAIR[1]], [PAIR[0], (SCOPE, "parent")],
    PAIR + [(TOKEN.lower(), "wrong")], PAIR + [(SCOPE.lower(), "parent")],
    PAIR + [PAIR[0]], PAIR + [PAIR[1]], PAIR + [("Authorization", "Bearer other")],
    PAIR + [("Authorization", "Basic test-token")], PAIR + [("X-PiPhi-Container-ID", "other")],
    PAIR + [("Authorization", "Bearer test-token"), ("authorization", "Bearer other")],
    [(TOKEN, "test-token,other"), PAIR[1]], [PAIR[0], (SCOPE, "test-container,parent")],
    [(TOKEN, b"\xff"), PAIR[1]],
])
async def test_ambiguous_or_wrong_pair(client, headers):
    state.runtime.auth.update(container_id="test-container", internal_token="test-token")
    response = await client.get("/entities", headers=headers)
    assert response.status_code == 401
    assert "test-token" not in response.text


@pytest.mark.parametrize("extra", [[], [("Authorization", "Bearer test-token")]])
async def test_provisioned_pair(client, extra):
    assert (await client.post("/config", headers=PAIR + extra, json={"id": "gateway"})).status_code == 200
    assert state.registry.get("gateway")["container_id"] == "test-container"
    assert not state.runtime.auth.internal_token


@pytest.mark.parametrize("path,body", [
    ("/config", {"id": "gateway", "containerId": "parent"}),
    ("/config", {"id": "gateway", "container_id": "test-container", "containerId": "parent"}),
    ("/config/sync", {"container_id": "parent", "configs": []}),
    ("/config/sync", {"container_id": "test-container", "configs": [{"id": "gateway", "container_id": "parent"}]}),
])
async def test_payload_cannot_rebind(client, path, body):
    response = await client.post(path, headers=PAIR, json=body)
    assert response.status_code == 401
    assert not state.registry.ids() and not state.runtime.auth.internal_token


async def test_unprovisioned_lifespan_skips_restore_and_scanner(client, monkeypatch):
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
    restore, start = AsyncMock(), AsyncMock()
    monkeypatch.setattr(lifecycle, "rehydrate_runtime_configs", restore)
    monkeypatch.setattr(state.gateway, "start", start)
    probe = AsyncMock(return_value={})
    monkeypatch.setattr(state.gateway, "diagnostics", probe)
    async with lifecycle.lifespan(app):
        assert (await client.get("/health")).status_code == 200
        restore.assert_not_awaited()
        start.assert_not_awaited()
        probe.assert_not_awaited()


@pytest.mark.parametrize("outer,inner", [("parent", "test-container"), ("test-container", "parent")])
async def test_restore_validates_before_removal(monkeypatch, outer, inner):
    state.registry.set("existing", {"config_id": "existing"})
    before = state.runtime.process_state.current_generation

    async def restore(**kwargs):
        await kwargs["apply_snapshot"](RuntimeConfigSnapshot(
            container_id=outer, generation=88, configs=[{"id": "gateway", "container_id": inner}],
        ))

    monkeypatch.setattr(lifecycle, "rehydrate_runtime_configs", restore)
    with pytest.raises(HTTPException, match="scope"):
        await lifecycle.startup_sync(state.runtime, None)
    assert state.registry.ids() == ["existing"]
    assert state.runtime.process_state.current_generation == before


async def test_unprovisioned_consumer_cannot_start_scanner(client, monkeypatch):
    scanner = AsyncMock()
    monkeypatch.setattr(state.gateway, "scanner", scanner)
    monkeypatch.setattr(state.gateway, "consumers", {})
    response = await client.put("/v1/ble/consumers/unknown", headers={"Authorization": "Bearer arbitrary-consumer"},
                                json={"matcher": {"service_uuids": ["180f"]}})
    assert response.status_code == 403
    assert not state.gateway.consumers
    scanner.start.assert_not_awaited()


@pytest.mark.parametrize("container,token", [
    ("parent", "test-token"), ("test-container", "parent-token"), ("parent", "parent-token"),
])
async def test_conflicting_provisioned_pairs_fail_closed(client, container, token):
    state.runtime.auth.update(container_id=container, internal_token=token)
    for headers in (PAIR, [(SCOPE, container), (TOKEN, token)]):
        assert (await client.get("/entities", headers=headers)).status_code == 503
    assert state.runtime.auth.resolve() == (container, token)


async def test_context_only_pair_stays_scoped(client, monkeypatch):
    monkeypatch.delenv("PIPHI_CONTAINER_ID")
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
    state.runtime.auth.update(container_id="test-container", internal_token="test-token")
    assert (await client.get("/entities", headers=PAIR)).status_code == 200
    assert (await client.get("/entities", headers=PAIR[:1])).status_code == 401


@pytest.mark.parametrize("overrides", [
    {"internal_token": "other"}, {"internalToken": "other"},
    {"internal_token": "test-token", "internalToken": "other"},
    {"containerId": "parent"}, {"configs": [{"id": "gateway", "internal_token": "other"}]},
])
async def test_snapshot_conflict_does_not_replace_live_state(client, overrides):
    snapshot = {"container_id": "test-container", "configs": [{"id": "gateway"}], "generation": 1}
    assert (await client.post("/config/sync", headers=PAIR, json=snapshot)).status_code == 200
    assert state.registry.get("gateway")["container_id"] == "test-container"
    before = state.registry.get("gateway")
    bad = {**snapshot, "generation": 2, "configs": [], **overrides}
    response = await client.post("/config/sync", headers=PAIR, json=bad)
    assert response.status_code == 401
    assert state.registry.get("gateway") is before
    assert state.runtime.process_state.current_generation == 1


@pytest.mark.parametrize("token", ["test-token", "other"])
async def test_mounted_snapshot_before_gateway_start(tmp_path, monkeypatch, token):
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(json.dumps({
        "container_id": "test-container", "internal_token": token, "generation": 7,
        "configs": [{"id": "gateway", "alias": "Restored"}],
    }))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(snapshot))
    fetch = AsyncMock(side_effect=httpx.ConnectError("synthetic offline Core"))
    monkeypatch.setattr(httpx.AsyncClient, "get", fetch)
    start, stop = AsyncMock(), AsyncMock()
    monkeypatch.setattr(state.gateway, "start", start)
    monkeypatch.setattr(state.gateway, "stop", stop)
    monkeypatch.setattr(state.gateway, "supervise", AsyncMock())
    if token != "test-token":
        with pytest.raises(HTTPException, match="scope"):
            async with lifecycle.lifespan(app):
                pytest.fail("foreign snapshot must abort startup")
        start.assert_not_awaited()
        fetch.assert_not_awaited()
        assert not state.registry.ids()
    else:
        async with lifecycle.lifespan(app):
            start.assert_awaited_once()
            assert state.registry.get("gateway")["alias"] == "Restored"
            assert state.runtime.process_state.current_generation == 7
        stop.assert_awaited_once()
        fetch.assert_awaited_once()
        assert fetch.await_args.kwargs["headers"] == dict(PAIR)
    assert state.runtime.auth.resolve() == ("test-container", "test-token")


@pytest.mark.parametrize("extra", [
    [("Authorization", "Bearer other-token-12345")], [PAIR[0]], [PAIR[1]],
])
async def test_consumer_rejects_mixed_credentials(client, provision_consumers, extra):
    provision_consumers("ble_" + "1" * 32, sensor="sensor-token-1234")
    headers = [("Authorization", "Bearer sensor-token-1234"), *extra]
    response = await client.put("/v1/ble/consumers/sensor", headers=headers,
                                json={"matcher": {"service_uuids": ["180f"]}})
    assert response.status_code == 401
    assert not state.gateway.consumers
    state.gateway.scanner.start.assert_not_awaited()


async def test_consumer_delete_cannot_reset_authority(client, provision_consumers, monkeypatch):
    provision_consumers("ble_" + "1" * 32, sensor="sensor-token-1234")
    monkeypatch.setattr(state.gateway, "scanner_state", "stopped")
    monkeypatch.setattr(state.gateway, "scan_mode", None)
    monkeypatch.setattr(state.gateway, "_checkpoint", [])
    path = "/v1/ble/consumers/sensor"
    body = {"matcher": {"device_handles": ["ble_" + "1" * 32], "service_uuids": ["180f"]}}
    headers = {"Authorization": "Bearer sensor-token-1234"}
    assert (await client.put(path, headers=headers, json=body)).status_code == 200
    assert (await client.delete(path, headers=headers)).status_code == 204
    headers["Authorization"] = "Bearer arbitrary-consumer"
    assert (await client.put(path, headers=headers, json=body)).status_code == 403
    state.gateway.scanner.start.assert_awaited_once()
    state.gateway.scanner.stop.assert_awaited_once()
