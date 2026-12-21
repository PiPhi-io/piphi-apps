import httpx
import pytest

from piphi_network_zigbee.sidecar_client import (
    SidecarMessageSubscriber,
    SidecarUnavailable,
    Zigbee2MqttSidecarClient,
)

BASE = "http://127.0.0.1:28720"
SHARED = "PIPHI_ZIGBEE2MQTT_SIDECAR_TOKEN"


@pytest.fixture
def sent(monkeypatch):
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", "managed")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "worker")
    monkeypatch.setenv(SHARED, "grant")
    monkeypatch.setenv("ZIGBEE2MQTT_SIDECAR_URL", BASE)
    requests = []

    def redirect(request):
        requests.append((str(request.url), request.headers.get("authorization")))
        return httpx.Response(307, headers={"location": "/admin"})

    transport = httpx.MockTransport(redirect)
    sync, asynchronous = httpx.Client, httpx.AsyncClient
    monkeypatch.setattr(httpx, "Client", lambda **kw: sync(transport=transport, **kw))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: asynchronous(transport=transport, **kw))
    return requests


@pytest.mark.anyio
@pytest.mark.parametrize("url", [BASE + "/other", BASE + "@example.invalid", BASE + "?q=1",
                                 BASE + "#fragment", BASE + "1", "http://localhost:28720", BASE])
async def test_unbound_or_missing_grant_never_sends_even_commands(sent, monkeypatch, url):
    if url == BASE:
        monkeypatch.delenv(SHARED)
    client = Zigbee2MqttSidecarClient(url)
    with pytest.raises(SidecarUnavailable):
        await client.devices()
    with pytest.raises(SidecarUnavailable):
        await client.mqtt_publish("z2m/lamp/set", {"state": "ON"})
    with pytest.raises(SidecarUnavailable):
        SidecarMessageSubscriber(base_url=url, topics=["z2m/lamp"],
                                 on_message=lambda *_: None)._poll_once()
    assert sent == []


@pytest.mark.anyio
async def test_bound_only_and_no_redirects(sent):
    client = Zigbee2MqttSidecarClient(BASE, token="worker")
    with pytest.raises(SidecarUnavailable):
        await client.snapshot()
    with pytest.raises(SidecarUnavailable):
        await client.mqtt_publish("z2m/lamp/set", {"state": "ON"})
    with pytest.raises(SidecarUnavailable):
        SidecarMessageSubscriber(base_url=BASE, topics=["z2m/lamp"],
                                 on_message=lambda *_: None)._poll_once()
    assert sent == [(BASE + path, "Bearer grant")
                    for path in ("/v1/snapshot", "/v1/mqtt/publish", "/v1/mqtt/messages")]


@pytest.mark.anyio
async def test_missing_authoritative_base_never_trusts_default(sent, monkeypatch):
    monkeypatch.delenv("ZIGBEE2MQTT_SIDECAR_URL")
    with pytest.raises(SidecarUnavailable):
        await Zigbee2MqttSidecarClient().snapshot()
    assert sent == []


@pytest.mark.anyio
async def test_managed_discovery_and_saved_devices_follow_rebound_service(monkeypatch):
    from types import SimpleNamespace

    from piphi_network_zigbee import state
    from piphi_network_zigbee.routes import commands, discovery, runtime

    bound = "http://host.docker.internal:39000"
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", "managed")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "worker")
    monkeypatch.setenv(SHARED, "grant")
    monkeypatch.setenv("ZIGBEE2MQTT_SIDECAR_URL", bound)
    requests = []

    def respond(request):
        requests.append((str(request.url), request.headers.get("authorization")))
        if request.url.path == "/v1/mqtt/publish":
            return httpx.Response(200, json={"ok": True, "status": "published",
                                             "topic": "zigbee2mqtt/lamp/get", "payload": {"state": ""}})
        return httpx.Response(200, json={"devices": [], "messages": [], "sequence": 0})

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(
        transport=httpx.MockTransport(respond), **kw))
    entries = {
        name: {"config_id": name, "device_id": name, "mqtt_topic": f"zigbee2mqtt/{name}",
               "sidecar_base_url": url}
        for name, url in (("lamp", BASE), ("plug", "http://untrusted.invalid"))
    }
    entries["legacy"] = {"config_id": "legacy", "device_id": "legacy",
                         "mqtt_topic": "zigbee2mqtt/kitchen/lamp"}
    registry = SimpleNamespace(entries=entries, get=entries.get, update_state=lambda *a, **kw: None)
    monkeypatch.setattr(state, "registry", registry)
    monkeypatch.setattr(runtime, "registry", registry)
    monkeypatch.setattr(commands, "registry", registry)
    await discovery.discover(discovery.IntegrationDiscoveryRequest(
        inputs={"sidecar_base_url": "http://untrusted.invalid"}))
    await runtime._refresh_mqtt_state()
    # Stop after the outgoing command, before the runtime schedules Core events.
    class Recorded(Exception):
        pass

    def recorded(*args):
        raise Recorded

    monkeypatch.setattr(commands, "append_runtime_event", recorded)
    with pytest.raises(Recorded):
        await commands._execute_registered_command(SimpleNamespace(
            command="refresh", config_id="lamp", device_id="lamp", args={},
            entity_id=None, model_extra={},
        ))
    assert requests == [(bound + path, "Bearer grant") for path in (
        "/v1/devices", "/v1/snapshot", "/v1/mqtt/messages", "/v1/mqtt/messages",
        "/v1/mqtt/publish",
    )]
    grouped = state._subscriptions_by_sidecar()
    assert list(grouped) == [(bound, "zigbee2mqtt")]
    assert {s.config_id for s in grouped[bound, "zigbee2mqtt"]} == {"lamp", "plug", "__bridge__"}


def test_hierarchical_names_excluded_from_import_and_legacy_batches(monkeypatch):
    from types import SimpleNamespace

    from piphi_network_zigbee import state
    from piphi_network_zigbee.mqtt_runtime import command_to_mqtt
    from piphi_network_zigbee.routes.discovery import _devices_from_inputs

    devices = [
        {"friendly_name": name, "ieee_address": f"0x{index:016x}"}
        for index, name in enumerate(("kitchen/lamp", "lamp", "bridge", "a+"), 1)
    ]
    discovered = _devices_from_inputs({"devices": devices}, sidecar_base_url=BASE)
    assert [device["friendly_name"] for device in discovered] == ["lamp"]
    entries = {
        name: {"config_id": name, "device_id": name, "mqtt_topic": f"zigbee2mqtt/{name}",
               "sidecar_base_url": BASE, "friendly_name": name}
        for name in ("lamp", "kitchen/lamp", "bridge", "a+")
    }
    monkeypatch.setattr(state, "registry", SimpleNamespace(entries=entries))
    batch = state._subscriptions_by_sidecar()[BASE, "zigbee2mqtt"]
    assert {s.config_id for s in batch} == {"lamp", "__bridge__"}
    with pytest.raises(ValueError):
        command_to_mqtt(entries["kitchen/lamp"], "refresh", {})


@pytest.mark.anyio
async def test_direct_import_rejects_hierarchical_topic(monkeypatch):
    from piphi_network_zigbee.main import app
    from piphi_network_zigbee.routes import config

    async def unexpected(*args):
        pytest.fail("invalid topic reached configuration")

    monkeypatch.setattr(config, "apply_config", unexpected)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
        response = await client.post("/config", json={
            "id": "test", "ieee_address": "0x00158d0000000002", "friendly_name": "kitchen/lamp",
        })
    assert response.status_code == 422
    assert response.json()["detail"] == "Unsupported Zigbee device topic"
