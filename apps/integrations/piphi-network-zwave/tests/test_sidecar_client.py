import httpx
import pytest

from piphi_network_zwave.sidecar_client import SidecarError, ZWaveSidecarClient

pytestmark = pytest.mark.anyio
ORIGIN = "http://127.0.0.1:4211"
URL = "PIPHI_ZWAVE_SIDECAR_URL"
TOKEN = "PIPHI_ZWAVE_SIDECAR_TOKEN"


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
        if request.url.path == "/command":
            return httpx.Response(307, headers={"Location": "http://other.invalid/collect"})
        return httpx.Response(200, json={"schema_version": "piphi.zwave.snapshot.v1"})

    def client(**kwargs):
        opened.append(kwargs)
        return real_client(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    return opened, sent


@pytest.mark.parametrize("token", [None, "", " ", "core-only", "bad,token", "bad token", "x\n", "replace-with-a-long-random-token"])
async def test_no_fallback_or_invalid_bearer(peer, monkeypatch, token):
    if token is None:
        monkeypatch.delenv(TOKEN)
    else:
        monkeypatch.setenv(TOKEN, token)
    with pytest.raises(SidecarError):
        await ZWaveSidecarClient().snapshot()
    assert peer == ([], [])


@pytest.mark.parametrize("url", [
    "", "http://sidecar", "http://127.0.0.1:9999", "http://attacker.invalid:4211",
    ORIGIN + "@other", ORIGIN + "/path", ORIGIN + "?", ORIGIN + "#", ORIGIN + "//",
    ORIGIN + "\n", ORIGIN + "\\other", "http://127.0.0.1:04211",
])
async def test_only_manifest_peer_can_receive_credentials(peer, monkeypatch, url):
    with pytest.raises(SidecarError):
        await ZWaveSidecarClient(base_url=url).snapshot()
    monkeypatch.setenv(URL, url)
    with pytest.raises(SidecarError):
        await ZWaveSidecarClient().snapshot()
    assert peer == ([], [])


async def test_no_override_or_stale_grant(peer, monkeypatch):
    with pytest.raises(SidecarError):
        await ZWaveSidecarClient(token="core-only").snapshot()
    client = ZWaveSidecarClient()
    monkeypatch.delenv(TOKEN)
    with pytest.raises(SidecarError):
        await client.snapshot()
    assert peer == ([], [])


async def test_private_bearer_no_proxy_or_redirect(peer):
    opened, sent = peer
    client = ZWaveSidecarClient()
    await client.snapshot()
    with pytest.raises(SidecarError) as error:
        await client.command(config_id="controller", command="refresh", idempotency_key="retry-1")
    assert "other.invalid" not in str(error.value)
    assert [str(req.url) for req in sent] == [ORIGIN + "/v1/zwave/snapshot", ORIGIN + "/command"]
    assert sent[1].headers["X-PiPhi-Idempotency-Key"] == "retry-1"
    for options, req in zip(opened, sent, strict=True):
        assert options.get("trust_env") is options.get("follow_redirects") is False
        assert req.headers.get_list("authorization") == ["Bearer parent-only"]
        assert "x-piphi-integration-token" not in req.headers and "x-container-id" not in req.headers
