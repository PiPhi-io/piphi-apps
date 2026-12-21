from uuid import uuid4

import httpx
import pytest
from anyio import fail_after
from piphi_runtime_kit_python import AutomationActionResult

from piphi_network_zigbee import state
from piphi_network_zigbee.main import app
from piphi_network_zigbee.routes.commands import automation_registry
from piphi_network_zigbee.routes.runtime import _refresh_mqtt_state
from piphi_network_zigbee.sidecar_client import (
    SidecarMessageSubscriber,
    SidecarUnavailable,
    Zigbee2MqttSidecarClient,
)

TOPIC = "zigbee2mqtt/lamp"
TARGET = {"device_id": "lamp", "config_id": "lamp"}
WRITE = {**TARGET, "command": "set_state", "args": {"on": True, "confirm": True}}


@pytest.fixture
async def bounded_wait():
    with fail_after(3):
        yield


@pytest.fixture
async def client(monkeypatch, bounded_wait):
    monkeypatch.setattr(state.registry, "entries", {})
    monkeypatch.setattr(state.registry, "state_snapshots", {})
    monkeypatch.setattr(state.registry, "recent_events", [])
    state.registry.set("lamp", {
        **TARGET, "mqtt_topic": TOPIC, "capabilities": ["state"],
        "control_enabled": True, "allowed_commands": ["set_state"],
    })
    state.registry.update_state("lamp", {
        "state": True, "connected": True, "availability": True,
        "availability_status": "online", "last_seen_at": "2025-01-01T00:00:00Z",
    }, device_id="lamp")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
        yield api


@pytest.mark.anyio
@pytest.mark.parametrize("reply", [None, {"ok": False, "status": "disconnected"}, {}])
async def test_refresh_failure_never_completes(client, monkeypatch, reply):
    async def post(self, path, body):
        if reply is None:
            raise SidecarUnavailable("offline")
        return reply

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "_post_json", post)
    response = await client.post("/command", json={
        **TARGET, "command": "refresh", "capability": "device.refresh",
    }, headers={"X-PiPhi-Idempotency-Key": uuid4().hex})
    assert response.status_code == 502
    assert not state.registry.recent_events
    assert_stale()


@pytest.mark.anyio
@pytest.mark.parametrize("scope", [
    {"capability": "device.refresh"},
    {"capability": "action.set_state", "capability_requirements": ["device.refresh"]},
    {"capability_requirements": "device.refresh"},
    {"capability_id": "device.refresh"},
])
async def test_refresh_scope_cannot_write(client, monkeypatch, scope):
    sent = []

    async def publish(self, *args, **kwargs):
        sent.append(args)
        return {"ok": True, "status": "confirmed"}

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "mqtt_publish_confirmed", publish)
    response = await client.post("/command", json={
        **TARGET, **scope, "command": "set_state", "args": {"on": True, "confirm": True},
    }, headers={"X-PiPhi-Idempotency-Key": uuid4().hex})
    assert response.status_code == 400
    assert not sent


def assert_stale():
    snapshot = state.registry.state_snapshots["lamp"]["state"]
    assert snapshot["connected"] is False
    assert snapshot["availability_status"] != "online"
    assert snapshot["state"] is True
    assert snapshot["last_seen_at"] == "2025-01-01T00:00:00Z"


@pytest.mark.anyio
async def test_old_unreachable_success_is_not_replayed_as_ok(client, monkeypatch):
    async def unexpected(*args):
        pytest.fail("ledger replay must not republish")

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "_post_json", unexpected)
    key = uuid4().hex
    await automation_registry.idempotency_store.put(
        f"refresh:{key}", AutomationActionResult.success({
            **TARGET, "command": "refresh", "ok": True,
            "mqtt": {"ok": False, "status": "unreachable"},
        }),
    )
    response = await client.post("/command", json={**TARGET, "command": "refresh"},
                                 headers={"X-PiPhi-Idempotency-Key": key})
    assert response.status_code == 502
    assert not state.registry.recent_events


@pytest.mark.anyio
@pytest.mark.parametrize("report", [
    {"state": "ON"},  # optimistic echo
    {"state": "ON", "battery": 77, "linkquality": 92},  # merged cache
])
async def test_matching_post_puback_report_is_not_device_proof(client, monkeypatch, report):
    publishes = []

    async def post(self, path, body):
        if path.endswith("/publish"):
            publishes.append(body)
            return {**body, "ok": True, "status": "published", "published_sequence": 7}
        if not body["after_sequence"]:
            return {"sequence": 5, "messages": [], "binding_generation": "one"}
        assert body["after_sequence"] == 7
        return {"sequence": 8, "binding_generation": "one", "messages": [
            {"sequence": 8, "topic": TOPIC, "payload": report},
        ]}

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "_post_json", post)
    headers = {"X-PiPhi-Idempotency-Key": uuid4().hex}
    results = [await client.post("/command", json=WRITE, headers=headers) for _ in range(2)]
    assert len(publishes) == 1
    for replayed, response in enumerate(results):
        assert response.status_code == 202
        body = response.json()
        assert body["ok"] is False and body["retryable"] is False
        assert body["effect_state"] == "unknown" and body["confirmation_pending"] is True
        assert body["replayed"] is bool(replayed)
        assert body["mqtt"]["status"] == "published"
        assert body["mqtt"]["published_sequence"] == 7
        assert body["mqtt"]["observed_sequence"] == 8
        assert body["mqtt"]["observed"] == {"state": "ON"}
    assert not state.registry.recent_events


@pytest.mark.anyio
async def test_legacy_confirmed_ledger_does_not_prove_device_effect(client, monkeypatch):
    async def unexpected(*args):
        pytest.fail("must not republish a legacy command")

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "_post_json", unexpected)
    key = uuid4().hex
    await automation_registry.idempotency_store.put(
        f"set_state:{key}", AutomationActionResult.success({
            **TARGET, "command": "set_state", "ok": True, "params": WRITE["args"],
            "target": {}, "dry_run": False,
            "mqtt": {"ok": True, "status": "confirmed", "outcome": "device_state_converged",
                     "topic": TOPIC + "/set", "payload": {"state": "ON"},
                     "published_sequence": 5, "binding_generation": "one",
                     "observed_sequence": 6, "observed": {"state": "ON"}},
        }),
    )
    response = await client.post("/command", json=WRITE, headers={"X-PiPhi-Idempotency-Key": key})
    assert response.status_code == 202
    assert response.json()["replayed"] is True and response.json()["ok"] is False
    assert response.json()["mqtt"]["status"] == "published"
    assert "device_state_converged" not in response.text
    assert not state.registry.recent_events


@pytest.mark.anyio
async def test_lost_post_publish_read_retains_only_puback(client, monkeypatch):
    publishes = []

    async def post(self, path, body):
        if path.endswith("/publish"):
            publishes.append(body)
            return {**body, "ok": True, "status": "published", "published_sequence": 7}
        if body["after_sequence"]:
            raise SidecarUnavailable("lost observation")
        return {"sequence": 5, "messages": [], "binding_generation": "one"}

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "_post_json", post)
    headers = {"X-PiPhi-Idempotency-Key": uuid4().hex}
    for _ in range(2):
        response = await client.post("/command", json=WRITE, headers=headers)
        assert response.status_code == 202 and response.json()["retryable"] is False
        assert response.json()["mqtt"]["published_sequence"] == 7
        assert "observed" not in response.json()["mqtt"]
    assert len(publishes) == 1 and not state.registry.recent_events


@pytest.mark.anyio
async def test_ambiguous_publish_is_terminal_per_key(client, monkeypatch):
    sent = []

    async def post(self, path, body):
        if path.endswith("/publish"):
            sent.append(body)
            raise SidecarUnavailable("lost reply")
        return {"sequence": 1, "messages": [], "binding_generation": "one"}

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "_post_json", post)
    headers = {"X-PiPhi-Idempotency-Key": uuid4().hex}
    replies = [await client.post("/command", json=WRITE, headers=headers) for _ in range(2)]
    assert len(sent) == 1
    assert sent[0]["binding_generation"] == "one"
    for response in replies:
        assert response.status_code == 202
        assert response.json()["outcome"] == "unknown"
        assert response.json()["retryable"] is False
        assert "mqtt" not in response.json()
    assert not state.registry.recent_events


@pytest.mark.anyio
async def test_ledger_rechecks_scope_and_intent(client):
    headers = {"X-PiPhi-Idempotency-Key": uuid4().hex}
    plan = dict(WRITE, dry_run=True)
    assert (await client.post("/command", json=plan, headers=headers)).status_code == 200
    assert (await client.post("/command", json=WRITE, headers=headers)).status_code == 409
    for update in ({"device_id": "other"}, {"target": {"config_id": "other"}},
                   {"args": {"on": False, "confirm": True}}):
        result = await client.post("/command", json={**plan, **update}, headers=headers)
        assert result.status_code == 409
    denied = await client.post("/command", json=dict(plan, args={"on": True}), headers=headers)
    assert denied.status_code == 400
    state.registry.get("lamp")["control_enabled"] = False
    assert (await client.post("/command", json=plan, headers=headers)).status_code == 403


@pytest.mark.anyio
async def test_toggle_rejected_before_dispatch(client):
    response = await client.post("/command", json=dict(
        WRITE, dry_run=True, args={"state": "TOGGLE", "confirm": True},
    ))
    assert response.status_code == 400


@pytest.mark.anyio
async def test_publish_acceptance_without_confirmation_never_completes(client, monkeypatch):
    async def accepted(self, *args, **kwargs):
        return {"ok": True, "status": "published"}

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "mqtt_publish_confirmed", accepted)
    response = await client.post("/command", json=WRITE)
    assert response.status_code == 202
    assert response.json()["effect_state"] == "unknown"
    assert "mqtt" not in response.json()
    assert not state.registry.recent_events


@pytest.mark.anyio
@pytest.mark.parametrize("messages", [[], [{"topic": TOPIC, "sequence": 3, "payload": {"state": "OFF"}}]])
async def test_journal_history_cannot_refresh_last_seen(client, monkeypatch, messages):
    async def post(self, path, body):
        return {"sequence": 3, "messages": messages}

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "_post_json", post)
    await _refresh_mqtt_state()
    assert_stale()
    messages.append({"topic": TOPIC, "sequence": 4, "payload": {"state": "OFF"}})

    async def fresh(self, path, body):
        assert body["after_sequence"] == 3
        return {"sequence": 4, "messages": messages}

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "_post_json", fresh)
    await _refresh_mqtt_state()
    current = state.registry.state_snapshots["lamp"]["state"]
    assert current["connected"] is True
    assert current["state"] is False


@pytest.mark.anyio
async def test_offline_bridge_blocks_command(client, monkeypatch):
    async def unexpected(*args):
        pytest.fail("offline bridge must not receive a publish")

    monkeypatch.setattr(Zigbee2MqttSidecarClient, "_post_json", unexpected)
    state.registry.update_state("lamp", {
        "bridge_available": False, "connected": False, "availability_status": "offline",
    }, device_id="lamp")
    response = await client.post("/command", json={
        **TARGET, "command": "set_state", "capability": "action.set_state",
        "args": {"on": True, "confirm": True},
    })
    assert response.status_code == 502
    assert not state.registry.recent_events


@pytest.mark.anyio
@pytest.mark.parametrize("change", [
    {"sequence": 4}, {"topic": "zigbee2mqtt/other"}, {"sequence": 6},
    {"stale": True}, {"retain": True}, {"payload": {"state": "ON", "connected": False}},
    {"payload": {"state": "ON", "availability": "offline"}},
    {"payload": {"state": "ON", "last_seen": "2020-01-01T00:00:00Z"}},
    {"payload": {"state": "ON", "ieee_address": "0x00158d000000000b"}},
    {"payload": {"state": "ON", "device": {"ieeeAddr": "0x00158d000000000b"}}},
    {"payload": {"state": "ON", "retained": True}},
    {"payload": {"state": "ON", "endpoint": "wrong"}},
    {"observed_at": "2020-01-01T00:00:00Z"},
])
async def test_confirmation_needs_fresh_matching_state(monkeypatch, change, bounded_wait):
    peer = Zigbee2MqttSidecarClient("http://sidecar")
    message = {"sequence": 5, "topic": TOPIC, "payload": {"state": "ON"}, **change}

    async def post(path, body):
        if path.endswith("/publish"):
            return {**body, "ok": True, "status": "published", "published_sequence": 4}
        if not body["after_sequence"]:
            return {"sequence": 4, "messages": [], "binding_generation": "one"}
        return {"sequence": 5, "messages": [message], "binding_generation": "one"}

    monkeypatch.setattr(peer, "_post_json", post)
    with pytest.raises(SidecarUnavailable):
        await peer.mqtt_publish_confirmed(
            TOPIC + "/set", {"state": "ON"}, timeout_seconds=0.02,
            expected_ieee="0x00158d000000000a", expected_endpoint="left",
        )


def test_subscriber_skips_history_duplicates_and_gap_replays(monkeypatch):
    seen = []
    subscriber = SidecarMessageSubscriber(
        base_url="http://sidecar", topics=[TOPIC],
        on_message=lambda topic, payload: seen.append(payload),
    )
    replies = iter([(3, None), (4, None), (4, None), (7, {"from_sequence": 5, "to_sequence": 6})])

    def respond(request):
        sequence, gap = next(replies)
        return httpx.Response(200, json={
            "sequence": sequence, "gap": gap,
            "messages": [{"sequence": sequence, "topic": TOPIC, "payload": {"power": sequence}}],
        })

    original = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    for _ in range(4):
        subscriber._poll_once()
    assert seen == [{"power": 4}]
