import asyncio
import importlib
import json
from copy import deepcopy
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from piphi_runtime_kit_python import schedule_telemetry_delivery

rf = importlib.import_module("piphi_network_433mhz.app")
pytestmark = pytest.mark.anyio
CORE = {"X-Container-Id": "owned", "X-PiPhi-Integration-Token": "core-token"}
BRIDGE = {"X-PiPhi-Bridge-Token": "bridge-token"}
DEVICE = {"id": "a", "model": "Nexus-TH", "station_id": "42"}
PACKET = {"model": "Nexus-TH", "id": 42, "temperature_C": 23.1}
INSTALLED = "aa48c6a7-88bf-40b1-83ca-a40c555160e0"
FOREIGN = "aa48c6a7-88bf-40b1-83ca-a40c555160e1"
REMOVAL = {"config_id": "a", "config": {
    **DEVICE, "config_id": "a", "container_id": "owned", "integration_id": INSTALLED,
}}


@pytest.fixture
async def client(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALLED)
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "owned")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "core-token")
    monkeypatch.setenv("RTL433_INGEST_TOKEN", "bridge-token")
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    monkeypatch.setattr(rf.runtime.auth, "container_id", "owned")
    monkeypatch.setattr(rf.runtime.auth, "internal_token", "core-token")
    monkeypatch.setattr(rf.runtime.process_state, "current_generation", None)
    monkeypatch.setattr(rf, "DISCOVERY_CACHE_PATH", tmp_path / "cache.json")
    monkeypatch.setattr(rf, "schedule_telemetry_delivery", Mock())
    rf.registry.entries.clear()
    rf.registry.state_snapshots.clear()
    rf.registry.recent_events.clear()
    rf.packet_fingerprints.clear()
    rf.recent_seen_devices.clear()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=rf.app), base_url="http://test") as peer:
        yield peer


async def test_runtime_scope_before_effects(client, monkeypatch):
    configure = AsyncMock()
    monkeypatch.setattr(rf, "configure_discovery_receiver", configure)
    monkeypatch.setattr(rf, "DISCOVERY_WAIT_SECONDS", 0)
    for name, value in CORE.items():
        response = await client.post("/config", headers=[*CORE.items(), (name, value)], json=DEVICE)
        assert response.status_code == 401
    raw = '{"container_id":"foreign","container_id":"owned",' + json.dumps(DEVICE)[1:]
    assert (await client.post("/config", headers=CORE, content=raw)).status_code == 401
    for path, body in (
        ("/config", {**DEVICE, "containerId": "other"}),
        ("/config/sync", {"container_id": "owned", "configs": [DEVICE, {"containerId": None}]}),
        ("/discover", {"inputs": {"containerId": "other"}}),
        ("/command", {"command": "clear_discovery_cache", "target": {"container_id": "other"}}),
    ):
        assert (await client.post(path, headers=CORE, json=body)).status_code == 401
    configure.assert_not_awaited()
    assert not rf.registry.ids()
    assert (await client.get("/entities?container_id=other", headers=CORE)).status_code == 401
    assert (await client.get("/entities", headers=BRIDGE)).status_code == 401


@pytest.mark.parametrize("path,body", [
    ("/deconfigure", REMOVAL),
    ("/deconfigure", {"config_id": "a"}),
    ("/deconfigure/a", None),
    ("/deconfigure/a", REMOVAL),
])
async def test_deconfigure_one_live_sensor_and_retry(client, path, body):
    for device in (REMOVAL["config"], {**DEVICE, "id": "b"}):
        assert (await client.post("/config", headers=CORE, json=device)).status_code == 200
    packet = await client.post("/ingest/rtl433", headers=BRIDGE, json=PACKET)
    assert packet.json()["matched_configs"] == 2
    sibling = deepcopy(rf.registry.state_snapshots["b"])
    events = len(rf.registry.recent_events)
    for removed in (True, False):
        response = await client.post(path, headers=CORE, json=body)
        assert response.status_code == 200
        receipt = response.json()
        assert receipt["config_id"] == "a" and receipt["removed"] is removed
        assert receipt["metadata"]["remaining_configs"] == ["b"]
        assert rf.registry.ids() == ["b"]
        assert rf.registry.state_snapshots == {"b": sibling}
        assert len(rf.registry.recent_events) == events + 1
    packet = await client.post("/ingest/rtl433", headers=BRIDGE, json={**PACKET, "temperature_C": 24})
    assert packet.json()["matched_configs"] == 1


@pytest.mark.parametrize("suffix,raw", [
    ("", ""), ("", "{}"), ("", '{"config":{}}'), ("", '{"config_id":false}'),
    ("", '{"config_id":" "}'), ("", '{"config_id":"a","config":null}'),
    ("", '{"config_id":"a","config":{"id":"b"}}'),
    ("", '{"config_id":"a","config":{"id":"a","configId":"b"}}'),
    ("", '{"config_id":"a","config_id":"a"}'),
    ("", '{"config_id":"a","configId":"a"}'),
    ("", '{"id":"a","config_id":"a"}'),
    ("", '{"config_id":"a","integration_id":"other","config":{"integrationId":"different"}}'),
    ("", '{"config_id":"a","config":{"container_id":"owned","containerId":"owned"}}'),
    ("", '{"config_id":"a","config":{"id":"b","id":"a"}}'),
    ("", '{"config_id":"a","config":{"containerId":"foreign"}}'),
    ("", '{"config_id":"a","integration_id":"other"}'),
    ("", '{"config_id":"a","config":{"integrationId":"aa48c6a7-88bf-40b1-83ca-a40c555160e1"}}'),
    ("/a", '{"id":"b"}'), ("/a", '{"config":{"config_id":"b"}}'),
    ("/a", '{"config_id":"a","configId":"a"}'), ("/a", "[]"),
    ("/a?configId=b", ""), ("/a?containerId=foreign", ""), ("/%20", ""),
    ("/a?containerId=owned&container_id=owned", ""),
])
async def test_deconfigure_rejects_ambiguous_target_before_effects(client, monkeypatch, suffix, raw):
    assert (await client.post("/config", headers=CORE, json=REMOVAL["config"])).status_code == 200
    remove = AsyncMock()
    monkeypatch.setattr(rf, "remove_config", remove)
    response = await client.post("/deconfigure" + suffix, headers=CORE, content=raw)
    assert response.status_code in (401, 403, 422)
    remove.assert_not_awaited()


async def test_deconfigure_requires_core_and_reports_failed_removal(client, monkeypatch):
    assert (await client.post("/config", headers=CORE, json=DEVICE)).status_code == 200
    remove = AsyncMock(side_effect=RuntimeError("private error"))
    monkeypatch.setattr(rf, "remove_config", remove)
    for path in ("/deconfigure", "/deconfigure/a"):
        for headers in ({}, BRIDGE, {**CORE, **BRIDGE}):
            assert (await client.post(path, headers=headers, json=REMOVAL)).status_code == 401
    remove.assert_not_awaited()
    response = await client.post("/deconfigure", headers=CORE, json=REMOVAL)
    assert response.status_code >= 500
    assert "private error" not in response.text
    remove.assert_awaited_once_with("a")
    assert rf.registry.ids() == ["a"]


@pytest.mark.parametrize("reported", [True, False])
async def test_deconfigure_does_not_acknowledge_still_active_config(client, monkeypatch, reported):
    assert (await client.post("/config", headers=CORE, json=DEVICE)).status_code == 200
    monkeypatch.setattr(rf, "remove_config", AsyncMock(return_value=reported))
    response = await client.post("/deconfigure", headers=CORE, json=REMOVAL)
    assert response.status_code == 500
    assert rf.registry.ids() == ["a"]


@pytest.mark.parametrize("key", ["integration_id", "integrationId"])
async def test_installed_scope_precedes_config_sync_and_removal(client, key):
    assert (await client.post("/config", headers=CORE, json=DEVICE)).status_code == 200
    before = deepcopy(rf.registry.state_snapshots)
    foreign = {key: FOREIGN}
    sync = {"container_id": "owned", "generation": 7, "configs": [{**DEVICE, "id": "b"}]}
    for path, body in (
        ("/config", {**DEVICE, **foreign}),
        ("/config", {**REMOVAL["config"], "integrationId": FOREIGN}),
        ("/config/sync", {**sync, **foreign}),
        ("/config/sync", {**sync, "configs": [*sync["configs"], {**DEVICE, **foreign}]}),
        ("/deconfigure", {"config_id": "a", "config": foreign}),
        ("/deconfigure/a", foreign),
        ("/deconfigure/missing", foreign),
    ):
        assert (await client.post(path, headers=CORE, json=body)).status_code in (401, 422)
        assert rf.registry.state_snapshots == before
        assert rf.runtime.process_state.current_generation is None
        assert len(rf.registry.recent_events) == 1
    assert rf.registry.entries["a"]["integration_id"] == INSTALLED


async def test_legacy_slug_does_not_authorize_arbitrary_uuid(client, monkeypatch):
    monkeypatch.delenv("PIPHI_INTEGRATION_ID")
    assert (await client.post("/config", headers=CORE, json=DEVICE)).status_code == 200
    assert rf.registry.entries["a"]["integration_id"] == rf.INTEGRATION_ID
    assert (await client.post("/deconfigure", headers=CORE, json=REMOVAL)).status_code == 401
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALLED)
    foreign = {**REMOVAL, "config": {**REMOVAL["config"], "integration_id": FOREIGN}}
    assert (await client.post("/deconfigure", headers=CORE, json=foreign)).status_code == 401
    assert (await client.post("/deconfigure", headers=CORE, json=REMOVAL)).json()["removed"]


async def test_legacy_configured_uuid_binds_retry_without_trusting_removal(client, monkeypatch):
    monkeypatch.delenv("PIPHI_INTEGRATION_ID")
    rf.reset_session()
    try:
        assert (await client.post("/config", headers=CORE, json=REMOVAL["config"])).status_code == 200
        wrong = {**DEVICE, "integration_id": FOREIGN}
        assert (await client.post("/config", headers=CORE, json=wrong)).status_code == 401
        for removed in (True, False):
            response = await client.post("/deconfigure", headers=CORE, json=REMOVAL)
            assert response.json()["removed"] is removed
            assert (await client.post("/deconfigure/a", headers=CORE, json=wrong)).status_code == 401
    finally:
        rf.reset_session()


async def test_restore_checks_row_and_device_installation_before_applying(client):
    rows = [{"config_id": "a", "config_data": DEVICE}]
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=rows)
    )) as core:
        for wrong in ({"integrationId": FOREIGN}, {"config_data": {**DEVICE, "integration_id": FOREIGN}}):
            rows[0] = {"config_id": "a", "config_data": DEVICE, **wrong}
            await rf.startup_sync(rf.runtime, core)
            assert not rf.registry.ids()
        rows[0] = {"config_id": "a", "config_data": DEVICE, "integration_id": INSTALLED}
        await rf.startup_sync(rf.runtime, core)
        assert rf.registry.entries["a"]["integration_id"] == INSTALLED


async def test_residual_snapshot_cleanup_and_incomplete_removal(client, monkeypatch):
    assert (await client.post("/config", headers=CORE, json=DEVICE)).status_code == 200
    with monkeypatch.context() as patch:
        patch.setattr(type(rf.registry), "remove", lambda registry, key: registry.entries.pop(key))
        response = await client.post("/deconfigure", headers=CORE, json=REMOVAL)
        assert response.status_code == 500
        assert "a" in rf.registry.state_snapshots
    retry = await client.post("/deconfigure", headers=CORE, json=REMOVAL)
    assert retry.json()["removed"] is False
    assert "a" not in rf.registry.state_snapshots


@pytest.mark.parametrize("unchanged_first", [True, False])
async def test_replay_cannot_revive_sensor_or_reset_live_sibling(client, unchanged_first):
    sibling = {**DEVICE, "id": "b"}
    snapshot = {"container_id": "owned", "generation": 7, "integration_id": INSTALLED,
                "configs": [DEVICE, sibling]}

    async def sync(**changes):
        response = await client.post("/config/sync", headers=CORE, json={**snapshot, **changes})
        assert response.status_code == 200
        return response.json()

    assert (await sync())["applied"] == ["a", "b"]
    assert (await client.post("/ingest/rtl433", headers=BRIDGE, json=PACKET)).json()["matched_configs"] == 2
    live = deepcopy(rf.registry.state_snapshots["b"])
    if unchanged_first:
        assert (await sync())["status"] == "synced"
        assert rf.registry.state_snapshots["b"] == live
    assert (await client.post("/deconfigure", headers=CORE, json=REMOVAL)).json()["removed"]
    events = len(rf.registry.recent_events)
    for invalid in (8.0, "8", True):
        response = await client.post("/config/sync", headers=CORE, json={**snapshot, "generation": invalid})
        assert response.status_code == 422
    wrong = {**snapshot, "generation": 8, "integration_id": FOREIGN}
    assert (await client.post("/config/sync", headers=CORE, json=wrong)).status_code == 401
    for generation in (7, 6, None):
        receipt = await sync(generation=generation)
        assert receipt["status"] == "stale_ignored"
        assert receipt["generation"] == 7 and receipt["active_config_ids"] == ["b"]
        assert receipt["applied"] == receipt["removed"] == []
        assert rf.registry.state_snapshots == {"b": live}
        assert len(rf.registry.recent_events) == events
    assert (await sync(configs=[sibling]))["status"] == "synced"
    assert rf.registry.state_snapshots == {"b": live}
    newer = await sync(generation=8)
    assert newer["generation"] == 8 and "a" in newer["applied"]
    assert set(rf.registry.ids()) == {"a", "b"}
    assert rf.registry.state_snapshots["b"] == live


async def test_bridge_is_independent_and_cannot_rebind(client, monkeypatch):
    path = "/ingest/rtl433"
    for headers in (CORE, [*BRIDGE.items(), *BRIDGE.items()], {**BRIDGE, **CORE}):
        assert (await client.post(path, headers=headers, json=PACKET)).status_code == 401
    monkeypatch.setenv("RTL433_INGEST_TOKEN", "core-token")
    response = await client.post(path, headers={"X-PiPhi-Bridge-Token": "core-token"}, json=PACKET)
    assert response.status_code == 503
    monkeypatch.delenv("RTL433_INGEST_TOKEN")
    assert (await client.post(path, json=PACKET)).status_code == 503
    assert not rf.packet_fingerprints and not rf.recent_seen_devices
    assert rf.runtime.auth.resolve() == ("owned", "core-token")


@pytest.mark.parametrize("missing", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_no_provisioning_no_effects(client, monkeypatch, missing):
    monkeypatch.delenv(missing)
    loader = Mock()
    monkeypatch.setattr(rf, "load_discovery_cache", loader)
    assert (await client.post("/config", headers=CORE, json=DEVICE)).status_code == 503
    assert (await client.post("/ingest/rtl433", headers=BRIDGE, json=PACKET)).status_code == 503
    core = AsyncMock()
    await rf.startup_sync(rf.runtime, core)
    await rf.handle_mqtt_packet(rf.MQTT_PACKET_TOPIC, {"packet": PACKET})
    core.get.assert_not_called()
    loader.assert_not_called()
    assert not rf.recent_seen_devices


async def test_health_is_read_only(client, monkeypatch):
    refresh = Mock(return_value=0)
    monkeypatch.setattr(rf, "refresh_availability", refresh)
    assert (await client.get("/health")).json() == {"status": "ok"}
    refresh.assert_not_called()


async def test_capture_time_reaches_telemetry(client):
    assert (await client.post("/config", headers=CORE, json=DEVICE)).status_code == 200
    packet = {**PACKET, "time": "2026-01-05T11:30:00+01:00"}
    response = await client.post("/ingest/rtl433", headers=BRIDGE, json=packet)
    assert response.json()["matched_configs"] == 1
    sent = rf.schedule_telemetry_delivery.call_args.kwargs
    assert sent["timestamp"] == "2026-01-05T10:30:00+00:00"
    assert sent["container_id"] == "owned"
    assert sent["auth_context"].resolve() == ("owned", "core-token")
    await rf.handle_mqtt_packet(rf.MQTT_PACKET_TOPIC, {
        "packet": {**PACKET, "temperature_C": 24}, "received_at": "2026-01-05T10:32:00Z",
    })
    rf.schedule_telemetry_delivery.assert_called_once()
    assert rf.registry.state_snapshots["a"]["state"]["captured_at"] is None


@pytest.mark.parametrize("fields", [
    {}, {"time": None}, {"time": True}, {"time": 0}, {"time": -1},
    {"time": "not a date"}, {"time": "2025-04-01 07:00:00"},
    {"time": "2025-04-01T07:00:00+01:75"},
    {"time": "2999-01-01T00:00:00Z"}, {"time": 32503680000},
    {"received_at": "2025-04-01T07:00:00Z", "timestamp": "2025-04-01T07:00:00Z"},
])
async def test_without_absolute_decoder_time_metrics_stay_local(client, fields):
    assert (await client.post("/config", headers=CORE, json=DEVICE)).status_code == 200
    response = await client.post("/ingest/rtl433", headers=BRIDGE, json={**PACKET, **fields})
    assert response.json()["matched_configs"] == 1
    state = rf.registry.state_snapshots["a"]["state"]
    assert state["available"] and state["last_metrics"]["temperature_c"] == 23.1
    rf.schedule_telemetry_delivery.assert_not_called()
    assert state["captured_at"] is None


async def test_mqtt_uses_only_packet_time_and_can_follow_an_undated_reading(client):
    assert (await client.post("/config", headers=CORE, json=DEVICE)).status_code == 200
    envelope = {"source": "rtl433", "received_at": "2025-04-01T09:00:00Z", "packet": PACKET}
    await rf.handle_mqtt_packet(rf.MQTT_PACKET_TOPIC, envelope)
    rf.schedule_telemetry_delivery.assert_not_called()
    envelope["packet"] = {**PACKET, "time": 1735689600.5}
    await rf.handle_mqtt_packet(rf.MQTT_PACKET_TOPIC, envelope)
    rf.schedule_telemetry_delivery.assert_called_once()
    assert rf.schedule_telemetry_delivery.call_args.kwargs["timestamp"] == "2025-01-01T00:00:00.500000+00:00"


async def test_only_valid_core_batch_can_restore(client, monkeypatch, tmp_path):
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps({"container_id": "owned", "configs": [DEVICE], "generation": 999}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    rows = [{"config_id": "a", "config_data": DEVICE}]
    requests = []

    def reply(request):
        requests.append(request)
        return httpx.Response(200, json=rows)

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as core:
        rows.append({"config_id": "b", "config_data": {**DEVICE, "id": "b", "containerId": "foreign"}})
        await rf.startup_sync(rf.runtime, core)
        assert not rf.registry.ids()
        rows.pop()
        await rf.startup_sync(rf.runtime, core)
    assert len(requests) == 2
    assert all(requests[0].headers[k] == v for k, v in CORE.items())
    assert rf.registry.entries["a"]["container_id"] == "owned"


async def test_sdk_receives_decoder_time_not_receipt_or_delivery_time(client, monkeypatch):
    sent = []

    def accept(request):
        sent.append(request)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(rf, "schedule_telemetry_delivery", schedule_telemetry_delivery)
    monkeypatch.setattr(rf, "now_iso", lambda: "2025-04-01T09:00:00+00:00")
    async with httpx.AsyncClient(transport=httpx.MockTransport(accept)) as core:
        monkeypatch.setattr(rf.runtime.process_state, "core_http_client", core)
        assert (await client.post("/config", headers=CORE, json=DEVICE)).status_code == 200
        packet = {**PACKET, "time": "2025-04-01T07:00:00Z"}
        assert (await client.post("/ingest/rtl433", headers=BRIDGE, json=packet)).status_code == 200
        await asyncio.gather(*rf.runtime.process_state.background_tasks)
    request, = sent
    assert json.loads(request.content)["timestamp"] == "2025-04-01T07:00:00+00:00"
    assert rf.registry.state_snapshots["a"]["state"]["captured_at"] == "2025-04-01T07:00:00+00:00"
    assert all(request.headers[k] == v for k, v in CORE.items())
    assert "X-PiPhi-Bridge-Token" not in request.headers
