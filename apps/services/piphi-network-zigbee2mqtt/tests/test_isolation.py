import httpx
import pytest
from mqtt_peer import DeterministicMqttModule

from piphi_network_zigbee2mqtt import state, zigbee2mqtt_mqtt
from piphi_network_zigbee2mqtt.adapter_detector import discover_adapters
from piphi_network_zigbee2mqtt.app import create_app
from piphi_network_zigbee2mqtt.bridge_models import MqttSettings
from piphi_network_zigbee2mqtt.broker_health import check_mqtt_tcp
from piphi_network_zigbee2mqtt.coordinator_probe import probe_coordinator
from piphi_network_zigbee2mqtt.mqtt_gateway import ManagedMqttGateway
from piphi_network_zigbee2mqtt.routes import bridge
from piphi_network_zigbee2mqtt.schemas import DeviceConfig

SELECTOR = "PIPHI_ZIGBEE2MQTT_TRANSPORT"


@pytest.mark.parametrize("value", ["fake", "  FaKe\t"])
def test_removed_selector_fails_before_startup_and_mqtt_import(monkeypatch, value):
    monkeypatch.setenv(SELECTOR, value)
    with pytest.raises(RuntimeError, match=SELECTOR):
        create_app()
    with pytest.raises(RuntimeError, match=SELECTOR):
        zigbee2mqtt_mqtt._load_paho_mqtt()


@pytest.mark.anyio
async def test_selector_blocks_config_before_probe_or_claim(monkeypatch, tmp_path):
    monkeypatch.setenv(SELECTOR, "FAKE")
    monkeypatch.setattr(state, "probe_coordinator", lambda port: pytest.fail("probe"))
    config = DeviceConfig(id="offline", host="test", serial_port="COM4",
                          coordinator_identity="usb:test:123", data_path=str(tmp_path))
    with pytest.raises(RuntimeError, match=SELECTOR):
        await state.apply_config(config)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("port", ["COM4", "tcp://radio.invalid:6638"])
def test_direct_coordinator_access_fails_before_io(monkeypatch, port):
    monkeypatch.setenv(SELECTOR, "fake")
    with pytest.raises(RuntimeError, match=SELECTOR):
        probe_coordinator(port)


@pytest.mark.anyio
async def test_running_app_rejects_selector_before_probe(monkeypatch, provider_headers):
    transport = httpx.ASGITransport(app=create_app())
    monkeypatch.setenv(SELECTOR, " fake ")
    monkeypatch.setattr(bridge, "probe_coordinator", lambda port: pytest.fail("probe"))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/v1/coordinator/probe", json={"port": "COM4"},
                                     headers=provider_headers)
        assert response.status_code == 503


@pytest.mark.anyio
async def test_standalone_requires_scoped_grants_before_dispatch(monkeypatch):
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/health")).status_code in (200, 503)
        for path in ("/v1/snapshot", "/diagnostics", "/state", "/v1/adapters"):
            assert (await client.get(path)).status_code == 503
        for path in ("/config/sync", "/command", "/discover", "/v1/permit-join",
                     "/v1/network-restore", "/v1/coordinator/probe", "/v1/supervisor/start"):
            assert (await client.post(path, json=[])).status_code == 503
        monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "provider")
        client.headers["authorization"] = "Bearer provider"
        for path in ("/v1/mqtt/publish", "/v1/mqtt/messages"):
            assert (await client.post(path, json=[])).status_code == 403
        monkeypatch.setenv("PIPHI_ZIGBEE2MQTT_SIDECAR_TOKEN", "provider")
        assert (await client.get("/v1/snapshot")).status_code == 503


@pytest.mark.anyio
async def test_root_path_cannot_bypass_parent_only_routes(provider_headers):
    transport = httpx.ASGITransport(app=create_app(), root_path="/helper")
    async with httpx.AsyncClient(transport=transport, base_url="http://test/helper",
                                headers=provider_headers) as client:
        for path in ("mqtt/publish", "mqtt/messages"):
            assert (await client.post(f"v1/{path}", json=[])).status_code == 403


@pytest.mark.anyio
async def test_selector_blocks_discovery_tcp_and_injected_peers(monkeypatch):
    peer = DeterministicMqttModule()
    gateway = ManagedMqttGateway(mqtt_module=peer)
    settings = MqttSettings()
    gateway.configure(settings)
    client = zigbee2mqtt_mqtt.Zigbee2MqttMqttClient(mqtt=settings, mqtt_module=peer)
    monkeypatch.setenv(SELECTOR, " Fake ")
    with pytest.raises(RuntimeError, match=SELECTOR):
        discover_adapters()
    with pytest.raises(RuntimeError, match=SELECTOR):
        await check_mqtt_tcp("mqtt://broker.invalid")
    with pytest.raises(RuntimeError, match=SELECTOR):
        gateway.configure(settings)
    with pytest.raises(RuntimeError, match=SELECTOR):
        gateway.publish_json("zigbee2mqtt/lamp/set", {"state": "ON"})
    with pytest.raises(RuntimeError, match=SELECTOR):
        await client.list_devices()
    with pytest.raises(RuntimeError, match=SELECTOR):
        await client.network_map()
    assert not peer.broker.published
    gateway.stop()
