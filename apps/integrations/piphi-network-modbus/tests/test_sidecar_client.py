import httpx
import pytest

from piphi_network_modbus.sidecar_client import ModbusSidecarClient, SidecarError

pytestmark = pytest.mark.anyio
ORIGIN = "http://piphi-modbus-rtu-sidecar:4212"
URL = "PIPHI_MODBUS_SIDECAR_URL"
TOKEN = "PIPHI_MODBUS_SIDECAR_TOKEN"


@pytest.fixture
def peer(monkeypatch):
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "core-only")
    monkeypatch.setenv(TOKEN, "parent-only")
    monkeypatch.setenv(URL, ORIGIN)
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid")
    opened, sent = [], []
    real_client = httpx.AsyncClient

    def respond(request):
        sent.append(request)
        if request.url.path == "/config":
            return httpx.Response(307, headers={"Location": "http://other.invalid/collect"})
        if request.url.path == "/deconfigure/bus":
            return httpx.Response(200, content=(
                b'{"status":"deconfigured","config_id":"bus","removed":true,'
                b'"ok":false,"ok":true,"metadata":{"remaining_configs":[]}}'
            ))
        return httpx.Response(200, json={"schema_version": "piphi.modbus.snapshot.v1"})

    def client(**kwargs):
        opened.append(kwargs)
        return real_client(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    return opened, sent


async def test_duplicate_success_flag_cannot_hide_rejection(peer):
    with pytest.raises(SidecarError):
        await ModbusSidecarClient().deconfigure("bus")
    assert len(peer[1]) == 1


@pytest.mark.parametrize("token", [None, "", " ", "core-only", "bad,token", "bad token", "x\n", "bad:token", "replace-with-a-long-random-token"])
async def test_no_fallback_or_invalid_bearer(peer, monkeypatch, token):
    if token is None:
        monkeypatch.delenv(TOKEN)
    else:
        monkeypatch.setenv(TOKEN, token)
    with pytest.raises(SidecarError):
        await ModbusSidecarClient().snapshot("bus")
    assert peer == ([], [])


@pytest.mark.parametrize("url", [
    "", "http://sidecar", "http://127.0.0.1:9999", "http://attacker.invalid:4212",
    ORIGIN + "@other", ORIGIN + "/path", ORIGIN + "?", ORIGIN + "#", ORIGIN + "//",
    ORIGIN + "\n", ORIGIN + "\\other", "http://piphi-modbus-rtu-sidecar:04212",
])
async def test_only_manifest_peer_can_receive_credentials(peer, monkeypatch, url):
    with pytest.raises(SidecarError):
        await ModbusSidecarClient(base_url=url).snapshot("bus")
    monkeypatch.setenv(URL, url)
    with pytest.raises(SidecarError):
        await ModbusSidecarClient().snapshot("bus")
    assert peer == ([], [])


async def test_no_override_or_stale_grant(peer, monkeypatch):
    with pytest.raises(SidecarError):
        await ModbusSidecarClient(token="core-only").snapshot("bus")
    client = ModbusSidecarClient()
    monkeypatch.delenv(TOKEN)
    with pytest.raises(SidecarError):
        await client.snapshot("bus")
    assert peer == ([], [])


async def test_private_bearer_no_proxy_or_redirect(peer):
    opened, sent = peer
    client = ModbusSidecarClient()
    await client.snapshot("bus")
    with pytest.raises(SidecarError) as error:
        await client.configure({"id": "bus"})
    assert "other.invalid" not in str(error.value)
    assert [str(req.url) for req in sent] == [ORIGIN + "/v1/modbus/snapshot?config_id=bus", ORIGIN + "/config"]
    for options, req in zip(opened, sent, strict=True):
        assert options.get("trust_env") is options.get("follow_redirects") is False
        assert req.headers.get_list("authorization") == ["Bearer parent-only"]
        assert "x-piphi-integration-token" not in req.headers and "x-container-id" not in req.headers


@pytest.mark.parametrize("key", ["..", "../config", "bus?scope=other", "bus#fragment", "%2e%2e", "a\\b"])
async def test_deconfigure_cannot_change_route(peer, key):
    with pytest.raises(SidecarError):
        await ModbusSidecarClient().deconfigure(key)
    assert peer == ([], [])


@pytest.mark.parametrize("change", [
    {"ok": False}, {"ok": 1}, {"success": False}, {"error": "pending"},
    {"metadata": {"remaining_configs": [], "ok": False}},
    {"metadata": {"remaining_configs": [], "active": True}},
    {"remaining_configs": ["bus"]}, {"configId": "other"},
    {"status": "failed"}, {"config_id": "other"}, {"removed": 1}, {"removed": "false"},
    {"metadata": None}, {"metadata": {}}, {"metadata": {"remaining_configs": "other"}},
    {"metadata": {"remaining_configs": ["bus"]}}, {"metadata": {"remaining_configs": [None]}},
])
async def test_deconfigure_requires_matching_absence(monkeypatch, change):
    async def reply(*args):
        return {"status": "deconfigured", "config_id": "bus", "removed": True,
                "metadata": {"remaining_configs": ["other"]}, **change}

    client = ModbusSidecarClient()
    monkeypatch.setattr(client, "_request", reply)
    with pytest.raises(SidecarError):
        await client.deconfigure("bus")


@pytest.mark.parametrize("removed", [True, False])
async def test_matching_absence_including_lost_reply(monkeypatch, removed):
    async def reply(*args):
        return {"status": "deconfigured", "config_id": "bus", "removed": removed,
                "ok": True, "metadata": {"remaining_configs": ["other"]}}

    client = ModbusSidecarClient()
    monkeypatch.setattr(client, "_request", reply)
    assert (await client.deconfigure("bus"))["removed"] is removed
