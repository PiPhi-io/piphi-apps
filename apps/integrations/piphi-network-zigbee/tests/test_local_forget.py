import asyncio
from uuid import uuid4

import httpx
import pytest

from piphi_network_zigbee import lifecycle, persistence, state
from piphi_network_zigbee.main import app
from piphi_network_zigbee.routes import config
from piphi_network_zigbee.sidecar_client import Zigbee2MqttSidecarClient

confirmed_publish = Zigbee2MqttSidecarClient.mqtt_publish_confirmed
IEEE = "0x00158d00000000af"
LIGHT = {
    "id": "old", "config_id": "old", "friendly_name": "hall", "ieee_address": IEEE,
    "capabilities": ["state"], "control_enabled": True, "allowed_commands": ["set_state"],
}


@pytest.fixture
async def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPHI_ZIGBEE_STATE_PATH", str(tmp_path / "configs.json"))
    monkeypatch.setattr(state.registry, "entries", {})
    monkeypatch.setattr(state.registry, "state_snapshots", {})
    monkeypatch.setattr(state.registry, "recent_events", [])
    monkeypatch.setattr(state, "mqtt_subscribers", {})
    monkeypatch.setattr(state, "pending_forgets", {})
    monkeypatch.setattr(lifecycle, "pending_forgets", state.pending_forgets)
    monkeypatch.setattr(config, "pending_forgets", state.pending_forgets)
    monkeypatch.setattr(state.SidecarMessageSubscriber, "start", lambda self: None)
    monkeypatch.setattr(state.SidecarMessageSubscriber, "stop", lambda self: None)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: None)
    published = []

    async def publish(self, topic, payload, **kwargs):
        published.append((topic, payload))
        return {"ok": True, "status": "confirmed", "outcome": "device_state_converged",
                "topic": topic, "payload": payload, "observed": payload,
                "binding_generation": "one", "published_sequence": 1, "observed_sequence": 2}

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "mqtt_publish", publish)
    monkeypatch.setattr(Zigbee2MqttSidecarClient, "mqtt_publish_confirmed", publish)
    generation = state.config_sync.get_current_generation()
    state.runtime.set_current_generation(None)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            assert (await client.post("/config", json=LIGHT)).status_code == 200
            yield client, published
    finally:
        state.runtime.set_current_generation(generation)


async def turn_on(client, slot="old", key=None):
    return await client.post("/command", headers={"X-PiPhi-Idempotency-Key": key or uuid4().hex},
                             json={"config_id": slot, "device_id": IEEE, "command": "set_state",
                                   "args": {"on": True, "confirm": True}})


async def restart():
    state.stop_mqtt_subscriptions()
    state.pending_forgets.clear()
    for slot in state.registry.ids():
        state.registry.remove(slot)
    state.runtime.set_current_generation(None)
    await lifecycle.startup_sync(None, None)


@pytest.mark.anyio
@pytest.mark.parametrize("body", [{"config": LIGHT}, {"config_id": "old"}, None])
async def test_forget_denies_even_cached_command_and_never_publishes_leave(runtime, body):
    client, published = runtime
    key = uuid4().hex
    assert (await turn_on(client, key=key)).status_code == 202
    response = await client.post("/deconfigure" if body else "/deconfigure/old", json=body)
    assert response.status_code == 200
    assert response.json()["removed"] is True
    assert (await turn_on(client, key=key)).status_code == 404
    assert (await turn_on(client)).status_code == 404
    assert not state.mqtt_subscribers
    assert response.json()["metadata"]["network_leave_requested"] is False
    assert (await client.post("/deconfigure/old")).json()["removed"] is False
    assert published == [("zigbee2mqtt/hall/set", {"state": "ON"})]


@pytest.mark.anyio
async def test_failed_config_rewrite_denies_before_and_after_restart(runtime, monkeypatch):
    client, published = runtime
    before = list(state.registry.recent_events)

    def disk_full(entries):
        raise OSError("disk full")

    with monkeypatch.context() as failed:
        failed.setattr(state, "save_entries", disk_full)
        response = await client.post("/deconfigure/old")
        assert response.status_code == 503
        assert state.registry.recent_events == before
        assert (await turn_on(client)).status_code == 404
        assert not state.mqtt_subscribers
    assert "old" in persistence.load_entries()
    await restart()
    assert (await turn_on(client)).status_code == 404
    assert (await client.post("/deconfigure/old")).json()["removed"] is True
    assert "old" not in persistence.load_entries()
    assert not published


@pytest.mark.anyio
@pytest.mark.parametrize("sync", [True, False])
async def test_rejoin_requires_fresh_binding_and_stale_snapshot_cannot_replace_it(runtime, sync):
    client, published = runtime
    stale = next(iter(state.mqtt_subscribers.values())).on_message
    snapshot = {"container_id": "test", "generation": 2, "configs": [], "deleted_config_ids": ["old"]}
    if sync:
        assert (await client.post("/config/sync", json=snapshot)).json()["removed"] == ["old"]
    else:
        assert (await client.post("/deconfigure/old")).json()["removed"] is True
    await restart()
    raw = {"friendly_name": "new-label", "ieee_address": IEEE.upper()}
    found = await client.post("/discover", json={"inputs": {"device": raw}})
    assert found.json()["devices"][0]["device_id"] == IEEE
    stale("zigbee2mqtt/hall", {"state": "ON"})
    assert not state.registry.state_snapshots
    assert (await turn_on(client)).status_code == 404
    assert (await client.post("/config", json=LIGHT)).status_code == 409
    new = dict(LIGHT, id="new", config_id="new", friendly_name="new-label")
    assert (await client.post("/config", json=new)).status_code == 200
    await restart()
    replay = {"container_id": "test", "generation": 1, "configs": [LIGHT]}
    assert (await client.post("/config/sync", json=replay)).status_code == 409
    assert (await turn_on(client)).status_code == 404
    assert (await turn_on(client, "new")).status_code == 202
    assert published == [("zigbee2mqtt/new-label/set", {"state": "ON"})]


@pytest.mark.anyio
async def test_unwritable_revocation_denies_and_requires_retry(runtime, monkeypatch):
    client, published = runtime
    before = list(state.registry.recent_events)
    with monkeypatch.context() as blocked:
        def deny(*args):
            raise PermissionError("read-only volume")

        blocked.setattr(type(persistence.state_path()), "replace", deny)
        assert (await client.post("/deconfigure/old")).status_code == 503
        assert state.registry.recent_events == before
        assert (await turn_on(client)).status_code == 404
        assert (await client.post("/config", json=LIGHT)).status_code == 409
    assert (await client.post("/deconfigure/old")).json()["removed"] is True
    await restart()
    assert (await turn_on(client)).status_code == 404
    assert not published


@pytest.mark.anyio
async def test_forget_during_journal_read_prevents_publish(runtime, monkeypatch):
    client, published = runtime

    async def read_messages(self, *args, **kwargs):
        if "after_sequence" not in kwargs:
            assert (await client.post("/deconfigure/old")).json()["removed"] is True
        return {"sequence": 1, "messages": [{"payload": {"state": "ON"}}]}

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "mqtt_publish_confirmed", confirmed_publish)
    monkeypatch.setattr(Zigbee2MqttSidecarClient, "mqtt_messages", read_messages)
    response = await turn_on(client)
    assert not published
    assert response.status_code == 409


@pytest.mark.anyio
async def test_no_completion_after_forget_during_mqtt_wait(runtime, monkeypatch):
    client, _ = runtime
    started, finish = asyncio.Event(), asyncio.Event()

    async def waiting(self, *args, **kwargs):
        started.set()
        await finish.wait()
        return {"ok": True}

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "mqtt_publish_confirmed", waiting)
    task = asyncio.create_task(turn_on(client))
    try:
        await asyncio.wait_for(started.wait(), 2)
        assert (await client.post("/deconfigure/old")).json()["removed"] is True
        before = list(state.registry.recent_events)
    finally:
        finish.set()
    assert (await task).status_code == 409
    assert state.registry.recent_events == before


@pytest.mark.anyio
async def test_conflicting_identity_and_contradictory_snapshot_never_forget(runtime):
    client, _ = runtime
    for body in ({}, {"config_id": "old", "config": {"config_id": "other"}},
                 {"config": dict(LIGHT, ieee_address="0x00158d00000000ee")}):
        assert (await client.post("/deconfigure", json=body)).status_code in (409, 422)
    snapshot = {"container_id": "test", "generation": 3, "configs": [LIGHT],
                "deleted_config_ids": ["old"]}
    assert (await client.post("/config/sync", json=snapshot)).status_code == 409
    assert state.registry.get("old")["device_id"] == IEEE


@pytest.mark.anyio
async def test_unknown_forget_is_a_noop_and_sync_omission_is_not_retirement(runtime):
    client, published = runtime
    assert (await client.post("/deconfigure/new")).json()["removed"] is False
    snapshot = {"container_id": "test", "generation": 1, "configs": []}
    assert (await client.post("/config/sync", json=snapshot)).json()["removed"] == ["old"]
    snapshot.update(generation=2, configs=[LIGHT])
    assert (await client.post("/config/sync", json=snapshot)).json()["applied"] == ["old"]
    other = dict(LIGHT, id="new", config_id="new", friendly_name="desk",
                 ieee_address="0x00158d00000000ee")
    assert (await client.post("/config", json=other)).status_code == 200
    assert (await client.post("/deconfigure/old")).json()["removed"] is True
    await restart()
    assert state.registry.ids() == ["new"]
    assert not published


@pytest.mark.anyio
async def test_failed_rejoin_does_not_announce_success_or_restore_commands(runtime, monkeypatch):
    client, published = runtime
    assert (await client.post("/deconfigure/old")).json()["removed"] is True
    before = list(state.registry.recent_events)

    def disk_full(entries):
        raise OSError("disk full")

    monkeypatch.setattr(state, "save_entries", disk_full)
    response = await client.post("/config", json=dict(LIGHT, id="new", config_id="new"))
    assert response.is_error
    assert state.registry.recent_events == before
    await restart()
    for slot in ("old", "new"):
        assert (await turn_on(client, slot)).status_code == 404
    assert not published
