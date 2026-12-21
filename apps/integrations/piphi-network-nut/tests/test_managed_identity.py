import httpx
import pytest

from piphi_network_nut.main import app
from piphi_network_nut.state import runtime

pytestmark = pytest.mark.asyncio
HEADERS = {"X-Container-Id": "rack", "X-PiPhi-Integration-Token": "fixture"}


@pytest.fixture(autouse=True)
def provision(monkeypatch):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "rack")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "fixture")
    monkeypatch.setattr(runtime.auth, "container_id", "")
    monkeypatch.setattr(runtime.auth, "internal_token", "")


async def test_first_caller_cannot_set_or_reuse_authority(monkeypatch):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=HEADERS) as client:
        monkeypatch.delenv("PIPHI_CONTAINER_ID")
        monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/contract")).status_code == 503
        assert not runtime.auth.container_id and not runtime.auth.internal_token
        runtime.auth.update(container_id="rack", internal_token="fixture")
        for container, token in [("", "fixture"), ("rack", " "), ("", "")]:
            monkeypatch.setenv("PIPHI_CONTAINER_ID", container)
            monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", token)
            for path in ("/discover", "/config", "/config/sync"):
                assert (await client.post(path, json={})).status_code == 503


async def test_scope_before_parsing_or_reconciliation():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for name in HEADERS:
            for value in ("", "other", HEADERS[name] + ",other"):
                assert (await client.get("/contract", headers={**HEADERS, name: value})).status_code == 401
            repeated = [*HEADERS.items(), (name, HEADERS[name])]
            assert (await client.get("/contract", headers=repeated)).status_code == 401
        client.headers.update(HEADERS)
        for key in ("containerId", "container_id"):
            assert (await client.get("/contract", params=[(key, "rack")] * 2)).status_code == 401
            raw = '{"%s":"other","%s":"rack"}' % (key, key)
            assert (await client.post("/config", content=raw)).status_code == 401
            for value in ("other", "", None, 1):
                body = {"container_id": "rack", "configs": [{"id": "a", "extras": [{key: value}]}]}
                assert (await client.post("/config/sync", json=body)).status_code == 401
        assert (await client.post("/config/sync", json={"containerId": "rack", "configs": []})).status_code == 200
        assert not runtime.auth.container_id and not runtime.auth.internal_token


async def test_config_scope_inherits_only_from_core(monkeypatch):
    from unittest.mock import AsyncMock

    apply = AsyncMock()
    monkeypatch.setattr("piphi_network_nut.routes.config.apply_config", apply)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=HEADERS) as client:
        body = {"id": "a", "host": "example.invalid"}
        conflict = {**body, "container_id": "rack", "containerId": "foreign"}
        assert (await client.post("/config", json=conflict)).status_code == 401
        apply.assert_not_called()
        assert (await client.post("/config", json=body)).status_code == 200
        assert apply.await_args.args[0].container_id == "rack"
        assert not runtime.auth.container_id and not runtime.auth.internal_token
