import asyncio
import json
import sqlite3
from contextlib import closing

import pytest
from mqtt_peer import (
    DeterministicMqttBroker,
    DeterministicMqttModule,
    SimulatedMessage,
    simulate_device_remove,
)

from piphi_network_zigbee2mqtt.bridge_models import MqttSettings
from piphi_network_zigbee2mqtt.commissioning import RemovalIntent
from piphi_network_zigbee2mqtt.mqtt_gateway import ManagedMqttGateway
from piphi_network_zigbee2mqtt.zigbee2mqtt_mqtt import (
    Zigbee2MqttMqttClient,
    Zigbee2MqttMqttError,
)

BASE = "home/zigbee2mqtt"
SETTINGS = MqttSettings(base_topic=BASE)
IEEE = "0x00158d00000000af"
REQUEST = f"{BASE}/bridge/request/device/remove"


class ScriptedBroker(DeterministicMqttBroker):
    def __init__(self, respond):
        super().__init__()
        self.respond = respond

    def emit(self, topic, payload, *, retain=False):
        super().emit(topic, payload, retain=retain)
        if "/bridge/request/" in topic:
            self.respond(self.clients[-1], topic.replace("/request/", "/response/"),
                         json.loads(payload))


def send(client, topic, response, *, retain=False):
    client.on_message(client, None, SimulatedMessage(topic, json.dumps(response).encode(), retain))


@pytest.mark.anyio
@pytest.mark.parametrize("noise", ["retained", "topic", "missing", "nested", "other", "status", "bad"])
async def test_shared_request_never_accepts_uncorrelated_or_malformed_reply(noise):
    def respond(client, topic, request):
        txn = request["transaction"]
        response = {"transaction": txn, "status": "ok", "data": {}}
        if noise == "missing":
            response.pop("transaction")
        if noise == "nested":
            response["data"]["transaction"] = response.pop("transaction")
        if noise == "other":
            response["transaction"] = "wrong"
        if noise == "status":
            response.pop("status")
        if noise == "bad":
            client.on_message(client, None, SimulatedMessage(topic, b"{"))
            return
        send(client, topic + ("/other" if noise == "topic" else ""), response,
             retain=noise == "retained")

    broker = ScriptedBroker(respond)
    client = Zigbee2MqttMqttClient(mqtt=SETTINGS, timeout_seconds=0.02,
                                   mqtt_module=DeterministicMqttModule(broker))
    with pytest.raises(Zigbee2MqttMqttError, match="Timed out"):
        await client.permit_join(value=False, time=1)
    assert len(broker.published) == 1


@pytest.mark.anyio
async def test_reconnect_does_not_repeat_request_and_first_matching_reply_wins():
    def respond(client, topic, request):
        if len(broker.published) == 1:
            client.on_connect(client, None, None, 0)
        reply = {"transaction": request["transaction"], "status": "error", "error": "denied",
                 "data": {}}
        send(client, topic, reply)
        send(client, topic, {"transaction": request["transaction"], "status": "ok", "data": {}})

    broker = ScriptedBroker(respond)
    client = Zigbee2MqttMqttClient(mqtt=SETTINGS, mqtt_module=DeterministicMqttModule(broker))
    result = await client.permit_join(value=False, time=1)
    assert len(broker.published) == 1
    assert not result.ok
    assert result.message == "denied"


@pytest.mark.parametrize("topic", [
    "zigbee2mqtt/bridge/request/device/remove",
    f"{BASE}/bridge/request/DEVICE/REMOVE",
    f"{BASE}/bridge/response/device/remove",
])
def test_generic_publish_cannot_bypass_device_removal_review(topic):
    broker = DeterministicMqttBroker()
    gateway = ManagedMqttGateway(mqtt_module=DeterministicMqttModule(broker))
    gateway.configure(SETTINGS)
    with pytest.raises(ValueError, match="reserved"):
        gateway.publish_json(topic, {"id": "0x00158d00000000af"})
    assert not broker.published


@pytest.mark.anyio
async def test_raw_request_response_cannot_publish_a_removal():
    broker = DeterministicMqttBroker()
    client = Zigbee2MqttMqttClient(mqtt=SETTINGS, timeout_seconds=0.02,
                                   mqtt_module=DeterministicMqttModule(broker))
    with pytest.raises(Zigbee2MqttMqttError, match="offline"):
        await client._request_response(request_topic=REQUEST,
                                       response_topic=REQUEST.replace("/request/", "/response/"),
                                       payload={"id": IEEE})
    assert not broker.published


@pytest.mark.parametrize("injected", [True, False])
def test_even_a_structured_intent_cannot_load_the_live_transport(monkeypatch, injected):
    def forbidden():
        pytest.fail("offline removal reached the Paho loader")

    monkeypatch.setattr("piphi_network_zigbee2mqtt.zigbee2mqtt_mqtt._load_paho_mqtt", forbidden)
    peer = DeterministicMqttModule() if injected else None
    client = Zigbee2MqttMqttClient(mqtt=SETTINGS, mqtt_module=peer, timeout_seconds=0.02)
    with pytest.raises(Zigbee2MqttMqttError, match="offline"):
        client._request_response_sync(
            request_topic=REQUEST, response_topic=REQUEST.replace("/request/", "/response/"),
            payload={"id": IEEE}, still_current=lambda: True,
            removal=RemovalIntent("op", "txn", BASE, "bridge", "config", IEEE, 7),
        )
    if peer:
        assert not peer.broker.published


def receipt(request):
    return {"status": "ok", "transaction": request["transaction"], "data": {
        "id": IEEE, "block": False, "force": False, "keep_config": False, "clear_cache": False,
    }}


async def exercise(tmp_path, broker, *, generation=7, current=None, operation="forget-1"):
    return await simulate_device_remove(
        broker=broker, ledger=tmp_path / "intent.db", operation_id=operation,
        base_topic=BASE, bridge_id="coordinator-A", config_id="binding-A",
        ieee=IEEE, generation=generation,
        current_binding=current or (lambda: ("coordinator-A", "binding-A", IEEE, 7)),
        timeout_seconds=0.03,
    )


@pytest.mark.anyio
async def test_pinned_remove_reply_requires_exact_echo_and_durable_intent_before_publish(tmp_path):
    observed = []

    def respond(client, topic, request):
        with closing(sqlite3.connect(tmp_path / "intent.db")) as db:
            observed.extend(db.execute(
                "SELECT operation_id, transaction_id, bridge_id, config_id, ieee, generation, outcome "
                "FROM removal_intents"
            ))
        send(client, topic, receipt(request), retain=True)
        send(client, topic, {**receipt(request), "transaction": "spurious"})
        send(client, topic, {"transaction": request["transaction"], "status": "ok", "data": {}})
        send(client, topic, receipt(request))

    broker = ScriptedBroker(respond)
    assert await exercise(tmp_path, broker) == "bridge_ok"
    message, = broker.published
    assert message.topic == REQUEST and not message.retain
    body = json.loads(message.payload)
    assert body == {"id": IEEE, "transaction": body["transaction"]}
    assert observed == [("forget-1", body["transaction"], "coordinator-A", "binding-A",
                         IEEE, 7, "pending")]
    assert await exercise(tmp_path, broker) == "bridge_ok"
    assert len(broker.published) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("noise", ["silent", "retained", "wrong_ieee", "force", "partial", "error"])
async def test_restart_after_publish_never_retries_or_infers_departure(tmp_path, noise):
    def respond(client, topic, request):
        response = receipt(request)
        if noise == "silent":
            return
        if noise == "wrong_ieee":
            response["data"]["id"] = "0x00158d00000000ee"
        if noise == "force":
            response["data"]["force"] = True
        if noise == "partial":
            response["data"].pop("clear_cache")
        if noise == "error":
            response.update(status="error", data={}, error="failed after attempted removal")
        send(client, topic, response, retain=noise == "retained")

    broker = ScriptedBroker(respond)
    expected = "bridge_error" if noise == "error" else "pending"
    assert await exercise(tmp_path, broker) == expected
    assert len(broker.published) == 1
    restarted = DeterministicMqttBroker()
    assert await exercise(tmp_path, restarted) == expected
    assert await exercise(tmp_path, restarted, operation="another") == "conflict"
    assert not restarted.published


@pytest.mark.anyio
@pytest.mark.parametrize("index", [0, 1, 2, 3])
async def test_stale_binding_prevents_publish_and_late_success(tmp_path, index):
    binding = ["coordinator-A", "binding-A", IEEE, 7]
    original = tuple(binding)
    binding[index] = ("bridge-B", "fresh", "0x00158d00000000ef", 8)[index]
    stale = tuple(binding)

    def respond(client, topic, request):
        binding[:] = stale
        send(client, topic, receipt(request))

    broker = ScriptedBroker(respond)
    assert await exercise(tmp_path, broker, current=lambda: tuple(binding)) == "stale"
    assert not broker.published
    binding[:] = original
    assert await exercise(tmp_path, broker, current=lambda: tuple(binding)) == "stale"
    assert len(broker.published) == 1
    assert await exercise(tmp_path, broker) == "pending"
    assert len(broker.published) == 1


@pytest.mark.anyio
async def test_change_between_reservation_and_suback_blocks_publish(tmp_path):
    broker = DeterministicMqttBroker()

    def current():
        generation = 8 if (tmp_path / "intent.db").exists() else 7
        return "coordinator-A", "binding-A", IEEE, generation

    assert await exercise(tmp_path, broker, current=current) == "stale"
    assert not broker.published


@pytest.mark.anyio
async def test_parallel_duplicate_and_later_enrollment_cannot_replay_pending(tmp_path):
    broker = DeterministicMqttBroker()
    results = await asyncio.gather(exercise(tmp_path, broker), exercise(tmp_path, broker))
    assert results == ["pending", "pending"]
    assert len(broker.published) == 1
    for operation in ("forget-1", "forget-2"):
        assert await exercise(
            tmp_path, broker, operation=operation, generation=8,
            current=lambda: ("coordinator-A", "binding-A", IEEE, 8),
        ) == "conflict"
    assert len(broker.published) == 1


@pytest.mark.anyio
async def test_broken_storage_blocks_dispatch_and_lost_receipt_cannot_be_retried(tmp_path):
    broker = DeterministicMqttBroker()
    with pytest.raises(sqlite3.OperationalError):
        await exercise(tmp_path / "absent", broker)
    assert not broker.published

    def respond(client, topic, request):
        with closing(sqlite3.connect(tmp_path / "intent.db")) as db:
            db.execute("""CREATE TRIGGER reject_receipt BEFORE UPDATE ON removal_intents
                          BEGIN SELECT RAISE(ABORT, 'disk fault'); END""")
        send(client, topic, receipt(request))

    broker = ScriptedBroker(respond)
    with pytest.raises(sqlite3.IntegrityError, match="disk fault"):
        await exercise(tmp_path, broker)
    assert await exercise(tmp_path, broker) == "pending"
    assert len(broker.published) == 1
