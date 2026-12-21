import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from piphi_network_zigbee import lifecycle, state
from piphi_network_zigbee.main import app
from piphi_network_zigbee.settings import DEFAULT_SIDECAR_BASE_URL
from piphi_network_zigbee.sidecar_client import Zigbee2MqttSidecarClient

FIRST = "0x00158d000000000a"
SECOND = "0x00158d000000000b"


@pytest.fixture
def offline(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPHI_ZIGBEE_STATE_PATH", str(tmp_path / "configs.json"))
    monkeypatch.setattr(state.SidecarMessageSubscriber, "start", lambda self: None)
    monkeypatch.setattr(state.SidecarMessageSubscriber, "stop", lambda self: None)
    monkeypatch.setattr(state, "mqtt_subscribers", {})
    yield httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    for key in ("slot-a", "slot-b", "old-label"):
        state.registry.remove(key)


@pytest.mark.anyio
async def test_discovery_config_and_entities_keep_ieee_across_label_reuse(offline):
    async with offline as client:
        for slot, label, address in (
            ("slot-a", "hall", FIRST),
            ("slot-a", "office", FIRST),
            ("slot-b", "hall", SECOND),
        ):
            raw = {"friendly_name": label, "ieeeAddress": address.upper()}
            response = await client.post("/discover", json={"inputs": {"device": raw}})
            (device,) = response.json()["devices"]
            for key in ("id", "config_id", "device_id", "ieee_address"):
                assert device[key] == address
            config = dict(device, id=slot, config_id=slot, device_id=label)
            assert (await client.post("/config", json=config)).status_code == 200
            assert state.registry.get(slot)["config"]["device_id"] == address
        entities = (await client.get("/entities")).json()["entities"]
        assert {
            e["config_id"]: (e["device_id"], e["name"], e["metadata"]["mqtt_topic"])
            for e in entities if e["config_id"] in ("slot-a", "slot-b")
        } == {
            "slot-a": (FIRST, "office", "zigbee2mqtt/office"),
            "slot-b": (SECOND, "hall", "zigbee2mqtt/hall"),
        }


@pytest.mark.anyio
async def test_reused_topic_delivers_only_to_current_ieee(offline, monkeypatch):
    deliveries = []
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: deliveries.append(kw))
    async with offline as client:
        config = {"id": "slot-a", "friendly_name": "hall", "capabilities": ["state"]}
        for address in (FIRST, SECOND):
            response = await client.post("/config", json=dict(config, ieee_address=address))
            assert response.status_code == 200
            subscriber = state.mqtt_subscribers[DEFAULT_SIDECAR_BASE_URL, "zigbee2mqtt"]
            if address == FIRST:
                stale_callback = subscriber.on_message
                old_subscriber = subscriber
                subscriber._apply_replay({"sequence": 1, "messages": []})
        assert subscriber is not old_subscriber
        subscriber._apply_replay({"sequence": 2, "messages": [
            {"sequence": 2, "topic": "zigbee2mqtt/hall", "payload": {"state": "OFF"}},
        ]})
        assert "state" not in state.registry.state_snapshots["slot-a"]["state"]
        stamp = datetime.now(UTC).isoformat()
        stale_callback("zigbee2mqtt/hall", {"state": "OFF", "last_seen": stamp})
        assert "state" not in state.registry.state_snapshots["slot-a"]["state"]
        subscriber.on_message("zigbee2mqtt/hall", {"state": "ON", "last_seen": stamp})
        assert state.registry.get("slot-a")["device_id"] == SECOND
        assert state.registry.state_snapshots["slot-a"]["state"]["state"] is True
        assert not deliveries


@pytest.mark.anyio
@pytest.mark.parametrize("envelope", [True, False])
async def test_stale_inventory_cannot_be_imported(offline, monkeypatch, envelope):
    row = {"friendly_name": "hall", "ieee_address": FIRST, "stale": not envelope}
    inventory = {"devices": [row], "stale": envelope}

    async def response(self, path):
        return inventory if path == "/v1/devices" else {}

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "_get_json", response)
    async with offline as client:
        for inputs in ({}, inventory):
            assert (await client.post("/discover", json={"inputs": inputs})).json()["devices"] == []


@pytest.mark.anyio
async def test_missing_ieee_never_imports_or_queries_unrelated_inventory(offline, monkeypatch):
    async def unexpected(*args):
        pytest.fail("explicit discovery must not query the sidecar")

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "devices", unexpected)
    raw = {"friendly_name": "hall", "device_id": FIRST}
    async with offline as client:
        for inputs in (raw, {"device": raw}, {"devices": [raw, dict(raw, ieee_address=" ")]}):
            response = await client.post("/discover", json={"inputs": inputs})
            assert response.json()["devices"] == []


@pytest.mark.anyio
async def test_sidecar_inventory_skips_label_only_rows(offline, monkeypatch):
    async def inventory(self, path):
        if path == "/v1/snapshot":
            return {"mqtt_base_topic": "house"}
        assert path == "/v1/devices"
        return {"devices": [
            {"friendly_name": "hall"},
            {"friendly_name": "hall", "ieee_address": FIRST},
        ]}

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "_get_json", inventory)
    async with offline as client:
        (device,) = (await client.post("/discover", json={})).json()["devices"]
        assert (device["device_id"], device["mqtt_topic"]) == (FIRST, "house/hall")


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["/config", "/config/sync"])
async def test_config_rejects_missing_or_invalid_ieee(offline, path):
    async with offline as client:
        for extra in ({}, {"ieee_address": " "}, {"ieee_address": "hall"}):
            config = {"id": "slot-a", "device_id": FIRST, "friendly_name": "hall", **extra}
            snapshot = {"container_id": "test", "generation": 1, "configs": [config]}
            response = await client.post(path, json=config if path == "/config" else snapshot)
            assert response.status_code == 422
            assert state.registry.get("slot-a") is None


@pytest.mark.anyio
async def test_restore_rebinds_stale_ids_and_skips_label_only_records(offline, monkeypatch):
    saved = {"friendly_name": "hall", "device_id": "hall", "mqtt_topic": "zigbee2mqtt/hall"}
    monkeypatch.setattr(lifecycle, "load_entries", lambda: {
        "old-label": saved, "slot-a": dict(saved, ieee_address=FIRST),
    })
    async with offline:
        await lifecycle.startup_sync(None, None)
        assert state.registry.get("old-label") is None
        assert state.registry.get("slot-a")["device_id"] == FIRST


@pytest.mark.anyio
async def test_setup_advertises_required_ieee_only_identity(offline):
    manifest = json.loads((Path(__file__).parents[1] / "src/manifest.json").read_text())
    assert manifest["identity"] == {"fields": ["ieee_address"]}
    async with offline as client:
        assert "ieee_address" in (await client.get("/ui-config")).json()["schema"]["required"]
