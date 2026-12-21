import httpx
import pytest

from piphi_network_weatherxm import state
from piphi_network_weatherxm.main import app
from piphi_network_weatherxm.schemas import DeviceConfig
from piphi_network_weatherxm.weatherxm import WeatherXMClient, WeatherXMError

BASE = "https://api.weatherxm.com/api/v1"
LAB = "http://localhost:9000/api/v1"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.setenv("PIPHI_ALLOW_TEST_BASE_URL", "1")
    monkeypatch.setenv("HTTPS_PROXY", "http://localhost:9999")
    requests = []
    options = []
    responses = []
    real_init = httpx.AsyncClient.__init__

    def handle(request):
        requests.append(request)
        return responses.pop(0) if responses else httpx.Response(200, json=[])

    def intercept(self, *args, **kwargs):
        if "transport" not in kwargs:
            options.append(dict(kwargs))
            kwargs["transport"] = httpx.MockTransport(handle)
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", intercept)
    return requests, options, responses


@pytest.mark.parametrize("url", [
    LAB, "https://[::1]/api/v1", "http://127.0.0.1", "http://api.weatherxm.com/api/v1",
    "https://api.weatherxm.com.example/api/v1", "https://api.weatherxm.com@localhost/api/v1",
    BASE + "?target=lab", BASE + "/../v2", BASE + "#fragment", "",
])
@pytest.mark.parametrize("credentials", [{"api_token": "synthetic"}, {"username": "test", "password": "synthetic"}])
def test_direct_client_rejects_override_before_transport(transport, url, credentials):
    with pytest.raises(ValueError, match="fixed to the WeatherXM"):
        WeatherXMClient(base_url=url, **credentials)
    assert not transport[1]


@pytest.mark.anyio
@pytest.mark.parametrize("key", ["base_url", "baseUrl"])
async def test_legacy_payload_rejected_before_discovery_setup_or_snapshot_mutation(
    transport, core_headers, monkeypatch, key
):
    monkeypatch.setattr(state.registry, "entries", {})
    monkeypatch.setattr(state.registry, "state_snapshots", {})
    config = {"id": "new", "station_id": "roof", key: LAB, "api_token": "synthetic"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://runtime",
                                 headers=core_headers) as peer:
        await peer.post("/config", json={"id": "keep", "station_id": "garden"})
        previous = state.registry.get("keep")
        assert previous is not None
        for path, body in (
            ("/discover", {"inputs": config}),
            ("/discover", {key: LAB, "inputs": {"api_token": "synthetic"}}),
            ("/config", config),
            ("/config/sync", {"container_id": "worker-a", "configs": [
                {"id": "first", "station_id": "yard", "api_token": "synthetic"}, config
            ]}),
        ):
            result = await peer.post(path, json=body)
            assert result.status_code == 422 and "synthetic" not in result.text
            assert not transport[1] and not transport[0]
            assert state.registry.get("keep") is previous


@pytest.mark.anyio
async def test_unvalidated_restored_config_fails_before_any_effect(transport):
    restored = DeviceConfig(id="restore", station_id="roof", api_token="synthetic").model_copy(
        update={"base_url": LAB}
    )
    with pytest.raises(ValueError, match="fixed to the WeatherXM"):
        await state.apply_config(restored)
    assert not transport[1] and state.registry.get("restore") is None


@pytest.mark.anyio
@pytest.mark.parametrize("login", [True, False])
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_credentials_never_follow_redirect_or_use_env_proxy(transport, login, status):
    requests, options, responses = transport
    responses.append(httpx.Response(status, headers={"Location": LAB}))
    args = {"username": "test", "password": "synthetic"} if login else {"api_token": "synthetic"}
    client = WeatherXMClient(**args)
    try:
        with pytest.raises(WeatherXMError):
            await client.devices()
    finally:
        await client.close()
    assert [str(r.url) for r in requests] == [BASE + ("/auth/login" if login else "/me/devices")]
    assert options[0].get("trust_env") is False
    assert options[0].get("follow_redirects") is False
