import json

import httpx
import pytest
from conftest import RUNTIME_HEADERS

from piphi_network_kaiterra_api import lifecycle, state
from piphi_network_kaiterra_api.app import create_app
from piphi_network_kaiterra_api.kaiterra import KaiterraClient, KaiterraContractError
from piphi_network_kaiterra_api.schemas import DeviceConfig

OFFICIAL = "https://api.kaiterra.com/v1"
LAB = "http://127.0.0.1:9000/v1"
DEVICE = {
    "id": "monitor", "api_key": "private-canary",
    "device_udid": "46048117-86a7-488e-9c58-708f3470ee11",
}


@pytest.fixture(autouse=True)
def retired_override(monkeypatch):
    monkeypatch.setenv("PIPHI_ALLOW_TEST_BASE_URL", "1")
    monkeypatch.setattr(state.runtime.process_state, "current_generation", None)


@pytest.fixture
def attempts(monkeypatch):
    calls = []

    def provider(request):
        calls.append(request.url.host)
        return httpx.Response(401)

    def factory(**kwargs):
        calls.append("constructed")
        return KaiterraClient(**kwargs, transport=httpx.MockTransport(provider))

    monkeypatch.setattr(state.runtime_data, "client_factory", factory)
    return calls


@pytest.mark.anyio
@pytest.mark.parametrize("url", [
    LAB, "https://localhost:8000/v1", "http://[::1]/v1", "", " ", OFFICIAL + "?key=test",
    OFFICIAL + "#lab", "https://api.kaiterra.com.invalid/v1", "http://api.kaiterra.com/v1",
    "https://api.kaiterra.com@localhost/v1", "https://api.kaiterra.com:8443/v1",
])
async def test_direct_client_rejects_invalid_endpoints_without_fallback(url):
    sent = []

    def peer(request):
        sent.append(request.url.host)
        return httpx.Response(200, json={})

    with pytest.raises(ValueError, match="official Kaiterra"):
        client = KaiterraClient(api_key="private-canary", base_url=url, transport=httpx.MockTransport(peer))
        try:
            await client.device_metadata(DEVICE["device_udid"])
        finally:
            await client.close()
    assert not sent
    with pytest.raises(ValueError):
        DeviceConfig(**DEVICE, base_url=url)


@pytest.mark.anyio
@pytest.mark.parametrize("alias", ["base_url", "baseUrl"])
@pytest.mark.parametrize("route", ["/config", "/config/sync", "/discover", "discovery-envelope", "startup"])
async def test_lab_endpoint_rejects_whole_batch_before_provider_effects(route, alias, attempts, caplog):
    bad = {**DEVICE, "id": "lab", alias: LAB}
    batch = [DEVICE, bad]
    state.registry.set("keep", {"config_id": "keep"})
    if route == "startup":
        rows = [{"config_data": item} for item in batch]
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=rows)), trust_env=False,
        ) as core:
            await lifecycle.startup_sync(state.runtime, core)
    else:
        body = {
            "/config": bad,
            "/config/sync": {"container_id": "container-test", "configs": batch, "generation": 7},
            "/discover": {"inputs": bad},
            "discovery-envelope": {alias: LAB, "inputs": DEVICE},
        }[route]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(), raise_app_exceptions=False),
            headers=RUNTIME_HEADERS, base_url="http://integration",
        ) as app:
            response = await app.post("/discover" if route == "discovery-envelope" else route, json=body)
        assert response.status_code == 422 and "canary" not in response.text and LAB not in response.text
    assert not attempts and state.registry.ids() == ["keep"]
    assert not state.runtime_data.poll_tasks and not state.runtime_data.clients
    assert "canary" not in caplog.text and LAB not in caplog.text


@pytest.mark.anyio
async def test_duplicate_endpoint_cannot_hide_lab_before_json_projection(attempts):
    raw = '{"base_url":"' + LAB + '","base_url":"' + OFFICIAL + '",' + json.dumps(DEVICE)[1:]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), headers=RUNTIME_HEADERS, base_url="http://integration",
    ) as app:
        assert (await app.post("/config", content=raw)).status_code == 422
    assert not attempts


@pytest.mark.anyio
@pytest.mark.parametrize("url", [None, OFFICIAL, OFFICIAL + "/"])
async def test_approved_destination_only_and_redirect_body_not_accepted(url):
    calls = []

    def peer(request):
        calls.append(request)
        return httpx.Response(302, headers={"Location": LAB}, json={"model": "not a valid reading"})

    client = KaiterraClient(api_key="private-canary", base_url=url, transport=httpx.MockTransport(peer))
    try:
        with pytest.raises(KaiterraContractError):
            await client.device_metadata(DEVICE["device_udid"])
    finally:
        await client.close()
    assert len(calls) == 1
    assert str(calls[0].url).split("?")[0] == f"{OFFICIAL}/devices/{DEVICE['device_udid']}"
    assert calls[0].url.params["key"] == "private-canary"
    assert DeviceConfig(**DEVICE, base_url=url).device_udid.get_secret_value() == DEVICE["device_udid"]


@pytest.mark.anyio
async def test_credential_clients_ignore_ambient_proxies_and_core_redirect(monkeypatch):
    calls = []

    def peer(request):
        calls.append(request)
        return httpx.Response(307, headers={"Location": LAB}) if len(calls) == 1 else httpx.Response(403)

    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:9010")
    client = KaiterraClient(api_key="private-canary", transport=httpx.MockTransport(peer))
    try:
        assert not client._session.trust_env and not client._session.follow_redirects
    finally:
        await client.close()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(peer), trust_env=False, follow_redirects=True,
    ) as core:
        await lifecycle.startup_sync(state.runtime, core)
    assert len(calls) == 1 and calls[0].headers["X-PiPhi-Integration-Token"] == "token-test"

    async def no_restore(_runtime, core):
        assert not core.trust_env and not core.follow_redirects

    monkeypatch.setattr(lifecycle, "startup_sync", no_restore)
    async with lifecycle.lifespan(None):
        assert not state.runtime.process_state.core_http_client.trust_env
    assert state.runtime.process_state.core_http_client is None
