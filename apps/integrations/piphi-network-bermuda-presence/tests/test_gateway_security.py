import json
from pathlib import Path

import httpx
import pytest

from piphi_network_bermuda_presence.gateway import BleGatewayClient as GatewayClient, GatewayError
from piphi_network_bermuda_presence.schemas import DeviceConfig

TOKEN = "gateway-capability-canary"
DEVICE = json.loads((Path(__file__).parents[1] / "examples/config.json").read_text())
FIELD = "api_token"


@pytest.mark.parametrize("consumer", ["a/b", ".", "-user", "a" * 65, "bad id"])
def test_consumer_ids_match_gateway_policy(consumer):
    with pytest.raises(ValueError):
        DeviceConfig.model_validate(DEVICE | {"consumer_id": consumer})
    DeviceConfig.model_validate(DEVICE | {"consumer_id": "A_1." + "x" * 60})


@pytest.mark.parametrize("url", [
    "http://localhost.bad", "http://127.0.0.1.bad", "http://localhost@other.test",
    "http://127.1", "http://[::1]bad", "https://canary@example.test",
    "https://gateway.test:", "https://gateway.test:0", "https://gateway.test:65536",
    "https://gateway.test:bad", "https://gateway.test/?canary", "https://gateway.test/#",
    "https://gateway.test\\@other.test", "https://gate\nway.test",
])
def test_reject_ambiguous_destinations_before_client_creation(url):
    with pytest.raises(ValueError):
        DeviceConfig.model_validate(DEVICE | {"gateway_url": url})
    with pytest.raises(ValueError):
        GatewayClient(url, TOKEN, transport=httpx.MockTransport(lambda _: pytest.fail("sent")))


@pytest.mark.parametrize("url", [
    "http://localhost:4210", "http://127.0.0.1", "http://[::1]:4210", "https://gateway.test/ble",
])
def test_supported_destinations(url):
    DeviceConfig.model_validate(DEVICE | {"gateway_url": url})


@pytest.mark.parametrize("value", [TOKEN, "short", "a" * 257, "x" * 20 + ",", "x" * 20 + " "])
def test_gateway_capability_cannot_be_runtime_token_or_malformed(monkeypatch, value):
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", TOKEN)
    with pytest.raises(ValueError):
        DeviceConfig.model_validate(DEVICE | {FIELD: value})


@pytest.mark.anyio
async def test_redirect_fails_and_environment_proxy_is_ignored(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "invalid-proxy://proxy.invalid")
    direct = GatewayClient("https://gateway.test", TOKEN)
    await direct.close()
    requests = []

    def redirect(request):
        requests.append(request)
        return httpx.Response(307, headers={"location": "https://other.test/"})

    client = GatewayClient("https://gateway.test", TOKEN, transport=httpx.MockTransport(redirect))
    try:
        with pytest.raises(GatewayError):
            await client.unregister("consumer")
    finally:
        await client.close()
    assert len(requests) == 1
    assert requests[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert "X-PiPhi-Integration-Token" not in requests[0].headers
    assert "X-Container-Id" not in requests[0].headers
