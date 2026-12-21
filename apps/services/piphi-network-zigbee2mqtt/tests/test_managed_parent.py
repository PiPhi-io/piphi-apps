import asyncio
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from mqtt_peer import DeterministicMqttModule

from piphi_network_zigbee2mqtt.app import create_app
from piphi_network_zigbee2mqtt.bridge_models import MqttSettings, Zigbee2MqttDevice
from piphi_network_zigbee2mqtt.mqtt_gateway import ManagedMqttGateway
from piphi_network_zigbee2mqtt.routes import bridge
from piphi_network_zigbee2mqtt.stopped_coordinator_evidence import _evidence_secret
from piphi_network_zigbee2mqtt.supervisor import AsyncioCommandRunner

WORKER = "PIPHI_INTEGRATION_INTERNAL_TOKEN"
SHARED = "PIPHI_ZIGBEE2MQTT_SIDECAR_TOKEN"
BASE = "http://127.0.0.1:28720"


def test_inventory_excludes_unroutable_names():
    for name in ("kitchen/lamp", "bridge", "a+", "#"):
        assert not Zigbee2MqttDevice(friendly_name=name).import_eligible
    assert Zigbee2MqttDevice(friendly_name="Kitchen Lamp").import_eligible


@pytest.fixture
def managed(monkeypatch):
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", "managed")
    monkeypatch.setenv(WORKER, "provider")
    monkeypatch.setenv(SHARED, "parent-grant")
    gateway = ManagedMqttGateway(mqtt_module=DeterministicMqttModule())
    gateway.configure(MqttSettings(server="mqtt://unused", base_topic="private/z2m"))
    monkeypatch.setattr(bridge, "mqtt_gateway", gateway)
    return httpx.ASGITransport(app=create_app())


@pytest.mark.anyio
async def test_parent_grant_cannot_administer_provider(managed):
    async with httpx.AsyncClient(transport=managed, base_url=BASE) as client:
        client.headers["authorization"] = "Bearer parent-grant"
        for path in ("/v1/devices", "/v1/network-restore", "/v1/permit-join",
                     "/v1/coordinator-migration/apply", "/config", "/command"):
            assert (await client.post(path, json=[])).status_code == 403
        assert (await client.get("/entities")).status_code == 403
        client.headers["authorization"] = "Bearer provider"
        assert (await client.get("/entities")).status_code == 200
        assert (await client.get("/v1/snapshot")).status_code == 200
        assert (await client.post("/v1/mqtt/messages", json={"topics": ["z2m/lamp"]})).status_code == 403


@pytest.mark.anyio
async def test_parent_mqtt_is_device_only(managed):
    async with httpx.AsyncClient(transport=managed, base_url=BASE,
                                headers={"authorization": "Bearer parent-grant"}) as client:
        for topic in ("z2m/bridge/request/permit_join", "private/z2m/bridge/request/options/set",
                      "z2m/lamp/availability", "z2m/bridge/set", "z2m/other/lamp/get"):
            result = await client.post("/v1/mqtt/publish", json={
                "topic": topic, "payload": {"state": "ON"}, "dry_run": True,
            })
            assert result.status_code == 403, topic
        for topic in ("z2m/lamp/get", "private/z2m/lamp/set"):
            result = await client.post("/v1/mqtt/publish", json={
                "topic": topic, "payload": {"state": "ON"}, "dry_run": True,
            })
            assert result.status_code == 200
        for topic in ("z2m/bridge/config", "z2m/lamp/set", "z2m/bridge/response/backup"):
            result = await client.post("/v1/mqtt/messages", json={"topics": [topic]})
            assert result.status_code == 403


@pytest.mark.anyio
async def test_managed_no_secrets_fails_closed(managed, monkeypatch):
    monkeypatch.delenv(WORKER)
    monkeypatch.delenv(SHARED)
    async with httpx.AsyncClient(transport=managed, base_url=BASE) as client:
        assert (await client.get("/v1/snapshot")).status_code == 503


def test_parent_cannot_sign_stop_evidence(managed, monkeypatch):
    monkeypatch.delenv("PIPHI_COORDINATOR_EVIDENCE_KEY", raising=False)
    monkeypatch.setenv(SHARED, "a" * 32)
    monkeypatch.setenv(WORKER, "b" * 32)
    assert _evidence_secret() == b"b" * 32


@pytest.mark.anyio
async def test_supervised_process_does_not_inherit_worker_secrets(managed, monkeypatch):
    async def inspect(*args, env, **kwargs):
        assert env is not None
        assert not {WORKER, SHARED, "PIPHI_COORDINATOR_EVIDENCE_KEY"}.intersection(env)
        raise FileNotFoundError

    monkeypatch.setattr("asyncio.create_subprocess_exec", inspect)
    await AsyncioCommandRunner().run(["pm2"])


@pytest.mark.anyio
async def test_real_parent_handshake(managed, monkeypatch):
    source = Path(__file__).resolve().parents[3] / "integrations/piphi-network-zigbee/src"
    if not source.exists():
        pytest.skip("requires sibling Zigbee integration checkout")
    monkeypatch.syspath_prepend(str(source))
    monkeypatch.setenv("ZIGBEE2MQTT_SIDECAR_URL", BASE)
    monkeypatch.setenv(WORKER, "zigbee-worker")
    from piphi_network_zigbee.sidecar_client import SidecarUnavailable, Zigbee2MqttSidecarClient

    async def provider(request):
        with monkeypatch.context() as env:
            env.setenv(WORKER, "provider")
            env.setenv(SHARED, "parent-grant")
            return await managed.handle_async_request(request)

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(
        transport=httpx.MockTransport(provider), **kw))
    parent = Zigbee2MqttSidecarClient(BASE)
    assert "configured" in await parent.snapshot()
    assert (await parent.mqtt_messages(["z2m/lamp", "z2m/lamp/availability",
                                        "z2m/bridge/state"]))["messages"] == []
    monkeypatch.setenv(SHARED, "zigbee-worker")
    with pytest.raises(SidecarUnavailable, match="binding"):
        await Zigbee2MqttSidecarClient(BASE).snapshot()
    monkeypatch.setenv(SHARED, "wrong-grant")
    with pytest.raises(SidecarUnavailable) as denied:
        await Zigbee2MqttSidecarClient(BASE).snapshot()
    assert isinstance(denied.value.__cause__, httpx.HTTPStatusError)
    assert denied.value.__cause__.response.status_code == 401
    assert os.getenv(WORKER) == "zigbee-worker"


@pytest.fixture
def mixed_bases(managed, monkeypatch):
    source = Path(__file__).resolve().parents[3] / "integrations/piphi-network-zigbee/src"
    if not source.exists():
        pytest.skip("requires sibling Zigbee integration checkout")
    monkeypatch.syspath_prepend(str(source))
    monkeypatch.setenv("ZIGBEE2MQTT_SIDECAR_URL", BASE)
    monkeypatch.setenv(WORKER, "zigbee-worker")
    from piphi_network_zigbee import state
    from piphi_network_zigbee.routes import runtime

    entries = {
        base: {
            "config_id": base, "device_id": base,
            "mqtt_base_topic": base, "mqtt_topic": f"{base}/lamp",
        }
        for base in ("oldbase", "z2m")
    }
    updates = {}
    def store(key, value, **kw):
        updates[key] = entries[key]["latest_state"] = value
        registry.state_snapshots[key] = {"state": value}

    registry = SimpleNamespace(
        entries=entries, get=entries.get, state_snapshots={},
        update_state=store,
    )
    monkeypatch.setattr(state, "registry", registry)
    monkeypatch.setattr(runtime, "registry", registry)
    monkeypatch.setattr(state, "mqtt_subscribers", {})
    monkeypatch.setattr(state, "append_runtime_event", lambda *a: None)
    monkeypatch.setattr(state, "deliver_state_telemetry", lambda *a: None)
    monkeypatch.setattr(state.SidecarMessageSubscriber, "start", lambda self: None)
    calls = []

    async def provider(request):
        with monkeypatch.context() as env:
            env.setenv(WORKER, "provider")
            response = await managed.handle_async_request(request)
            calls.append((json.loads(request.content), response.status_code))
            return httpx.Response(response.status_code, content=await response.aread())

    sync, asynchronous = httpx.Client, httpx.AsyncClient
    monkeypatch.setattr(httpx, "Client", lambda **kw: sync(
        transport=httpx.MockTransport(lambda req: asyncio.run(provider(req))), **kw))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: asynchronous(
        transport=httpx.MockTransport(provider), **kw))
    bridge.mqtt_gateway._append_message("private/z2m/lamp", {"state": "ON"})
    return state, runtime, calls, updates


def test_stale_base_cannot_block_poll_or_share_cursor_and_bridge_state(mixed_bases):
    from piphi_network_zigbee.sidecar_client import SidecarUnavailable

    state, _, calls, updates = mixed_bases
    state.reconcile_mqtt_subscriptions()
    active = next(s for s in state.mqtt_subscribers.values() if "z2m/lamp" in s.topics)
    active._poll_once()
    assert "z2m" not in updates
    bridge.mqtt_gateway._append_message("private/z2m/lamp", {"state": "ON"})
    active._poll_once()
    assert updates["z2m"]["state"] is True
    stale = next(s for s in state.mqtt_subscribers.values() if "oldbase/lamp" in s.topics)
    with pytest.raises(SidecarUnavailable):
        stale._poll_once()
    assert calls[-1][1] == 403
    assert set(stale.topics) == {"oldbase/lamp", "oldbase/lamp/availability",
                                 "oldbase/bridge/state", "oldbase/bridge/info", "oldbase/bridge/health"}
    assert stale.snapshot()["sequence"] == 0
    assert active.snapshot()["sequence"] == 2
    stale.on_gap({"from_sequence": 1, "to_sequence": 4})
    assert updates["oldbase"]["availability_reason"] == "journal_gap:1-4"
    assert updates["z2m"]["connected"] is True
    bridge.mqtt_gateway._append_message("private/z2m/bridge/state", "offline")
    active._poll_once()
    assert calls[-1][0]["after_sequence"] == 2
    assert updates["z2m"]["bridge_available"] is False
    assert updates["oldbase"]["availability_reason"] == "journal_gap:1-4"
    assert len(state.mqtt_subscription_snapshot()["servers"]) == 2
    del state.registry.entries["oldbase"]
    state.reconcile_mqtt_subscriptions()
    assert list(state.mqtt_subscribers.values()) == [active]
    assert active.snapshot()["sequence"] == 3
    asyncio.run(state_refresh(active, mixed_bases))


async def state_refresh(active, mixed_bases):
    _, runtime, calls, updates = mixed_bases
    bridge.mqtt_gateway._append_message("private/z2m/lamp", {"state": "OFF"})
    await runtime._refresh_mqtt_state()
    assert calls[-1][0]["after_sequence"] == 3
    assert updates["z2m"]["connected"] is False
    assert active.snapshot()["sequence"] == 4


@pytest.mark.anyio
async def test_stale_base_does_not_abort_active_refresh(mixed_bases):
    state, runtime, calls, updates = mixed_bases
    await runtime._refresh_mqtt_state()
    assert [status for _, status in calls] == [403, 200]
    assert updates["oldbase"]["availability_reason"] == "topic_denied"
    assert updates["z2m"]["connected"] is False
    bridge.mqtt_gateway._append_message("private/z2m/lamp", {"state": "ON"})
    await runtime._refresh_mqtt_state()
    assert updates["z2m"]["state"] is True
    del state.registry.entries["z2m"]
    with pytest.raises(runtime.HTTPException) as denied:
        await runtime._refresh_mqtt_state()
    assert denied.value.status_code == 502


@pytest.mark.anyio
@pytest.mark.parametrize("scenario", ["before_ack", "rebind", "new", "rebind_before_send"])
async def test_real_parent_publish_fence(mixed_bases, monkeypatch, scenario):
    from piphi_network_zigbee.sidecar_client import PublicationUnknown, Zigbee2MqttSidecarClient

    peer = Zigbee2MqttSidecarClient(BASE)
    gateway = bridge.mqtt_gateway
    post = peer._post_json

    async def inject(path, body):
        if path.endswith("/publish"):
            if scenario == "rebind_before_send":
                gateway.configure(MqttSettings(server="mqtt://second.invalid", base_topic="private/z2m"))
            if scenario != "rebind":
                gateway._append_message("private/z2m/lamp", {"state": "ON"})
            receipt = await post(path, body)
            if scenario == "rebind":
                gateway.configure(MqttSettings(server="mqtt://second.invalid", base_topic="private/z2m"))
            if scenario != "before_ack":
                gateway._append_message("private/z2m/lamp", {"state": "ON"})
            return receipt
        return await post(path, body)

    monkeypatch.setattr(peer, "_post_json", inject)
    action = peer.mqtt_publish_confirmed("z2m/lamp/set", {"state": "ON"}, timeout_seconds=0.2)
    if scenario == "new":
        result = await action
        assert result["status"] == "confirmed"
        assert result["observed_sequence"] > result["published_sequence"]
    else:
        with pytest.raises(PublicationUnknown):
            await action
        if scenario == "rebind_before_send":
            assert not gateway._mqtt_module.broker.published


@pytest.mark.parametrize("operation", ["stop", "rebind"])
def test_dispatch_serializes_retirement_but_not_ack_wait(managed, monkeypatch, operation):
    from piphi_network_zigbee2mqtt.zigbee2mqtt_mqtt import Zigbee2MqttMqttError

    gateway = bridge.mqtt_gateway
    client = gateway._client
    generation = gateway.replay(["z2m/lamp"]).binding_generation
    entering, release, waiting, acknowledge = (threading.Event() for _ in range(4))
    retiring = threading.Event()
    order = []

    def wait_for_publish(timeout):
        waiting.set()
        assert acknowledge.wait(2)

    def enqueue(*args, **kwargs):
        entering.set()
        assert release.wait(2)
        order.append("enqueued")
        return SimpleNamespace(rc=0, wait_for_publish=wait_for_publish, is_published=lambda: True)

    def retire():
        retiring.set()
        if operation == "stop":
            gateway.stop()
        else:
            gateway.configure(MqttSettings(server="mqtt://next.invalid", base_topic="private/z2m"))
        order.append("retired")

    monkeypatch.setattr(client, "publish", enqueue)
    with ThreadPoolExecutor(max_workers=2) as pool:
        action = pool.submit(gateway.publish_json, "z2m/lamp/set", {"state": "ON"},
                             binding_generation=generation)
        try:
            assert entering.wait(2)
            change = pool.submit(retire)
            assert retiring.wait(2)
            with pytest.raises(TimeoutError):
                change.result(timeout=0.1)
            release.set()
            assert waiting.wait(2)
            change.result(timeout=1)
            assert order == ["enqueued", "retired"]
        finally:
            release.set()
            acknowledge.set()
        with pytest.raises(Zigbee2MqttMqttError, match="unknown"):
            action.result(timeout=1)


@pytest.mark.anyio
@pytest.mark.parametrize("subscribed", [True, False])
async def test_parent_rebind_consumes_only_proven_live_batch(mixed_bases, monkeypatch, subscribed):
    state, runtime, _, updates = mixed_bases
    del state.registry.entries["oldbase"]
    if subscribed:
        state.reconcile_mqtt_subscriptions()
    await runtime._refresh_mqtt_state()
    gateway = bridge.mqtt_gateway
    settings = MqttSettings(server="mqtt://next.invalid", base_topic="private/z2m")
    gateway.configure(settings)
    broker = gateway._mqtt_module.broker
    broker.emit("private/z2m/lamp", {"state": "ON"})
    broker.emit("private/z2m/lamp", {"state": "OFF"}, retain=True)
    await runtime._refresh_mqtt_state()
    assert updates["z2m"]["connected"] is True
    assert updates["z2m"]["state"] is True
    last_seen = updates["z2m"]["last_seen_at"]

    # An independent provider may have higher numbers but unrelated history.
    replacement = ManagedMqttGateway(mqtt_module=DeterministicMqttModule())
    replacement.configure(settings)
    for _ in range(5):
        replacement._mqtt_module.broker.emit("private/z2m/lamp", {"state": "OFF"})
    monkeypatch.setattr(bridge, "mqtt_gateway", replacement)
    await runtime._refresh_mqtt_state()
    assert updates["z2m"]["connected"] is False
    assert updates["z2m"]["state"] is True
    assert updates["z2m"]["last_seen_at"] == last_seen
    replacement._mqtt_module.broker.emit("private/z2m/lamp", {"state": "OFF"})
    await runtime._refresh_mqtt_state()
    assert updates["z2m"]["connected"] is True
    assert updates["z2m"]["state"] is False
