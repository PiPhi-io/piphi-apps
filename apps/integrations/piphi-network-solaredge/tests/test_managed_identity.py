import json
from unittest.mock import AsyncMock

import httpx
import pytest

from solar_edge import state
from solar_edge.main import app
from solar_edge.persistence import ConfigStore

pytestmark = pytest.mark.anyio
HEADERS = {"X-Container-Id": "site", "X-PiPhi-Integration-Token": "fixture"}


@pytest.fixture(autouse=True)
def provision(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "site")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "fixture")
    monkeypatch.setattr(state.runtime.auth, "container_id", "")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "")
    monkeypatch.setattr(state, "config_store", ConfigStore(tmp_path / "configs.json"))


async def test_first_caller_cannot_set_or_reuse_authority(monkeypatch):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=HEADERS) as client:
        monkeypatch.delenv("PIPHI_CONTAINER_ID")
        monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/contract")).status_code == 503
        assert not state.runtime.auth.container_id and not state.runtime.auth.internal_token
        state.runtime.auth.update(container_id="site", internal_token="fixture")
        for container, token in [("", "fixture"), ("site", " "), ("", "")]:
            monkeypatch.setenv("PIPHI_CONTAINER_ID", container)
            monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", token)
            for path in ("/discover", "/config", "/config/sync", "/oauth/start"):
                assert (await client.post(path, json={})).status_code == 503
            assert (await client.get("/oauth/callback?state=x&code=x&site_id=1")).status_code == 503


async def test_scope_before_parsing_or_reconciliation():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for name in HEADERS:
            for value in ("", "other", HEADERS[name] + ",other"):
                assert (await client.get("/contract", headers={**HEADERS, name: value})).status_code == 401
            repeated = [*HEADERS.items(), (name, HEADERS[name])]
            assert (await client.get("/contract", headers=repeated)).status_code == 401
        client.headers.update(HEADERS)
        for key in ("containerId", "container_id"):
            assert (await client.get("/contract", params=[(key, "site")] * 2)).status_code == 401
            raw = '{"%s":"other","%s":"site"}' % (key, key)
            assert (await client.post("/config", content=raw)).status_code == 401
            for value in ("other", "", None, 1):
                body = {"container_id": "site", "configs": [{"id": "a", "extras": [{key: value}]}]}
                assert (await client.post("/config/sync", json=body)).status_code == 401
        assert (await client.post("/config/sync", json={"containerId": "site", "configs": []})).status_code == 200
        assert not state.runtime.auth.container_id and not state.runtime.auth.internal_token


async def test_oauth_uses_managed_alias_and_rechecks_pending_scope(monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    monkeypatch.setattr(state.oauth_client, "client_id", "fixture")
    monkeypatch.setattr(state.oauth_client, "client_secret", "fixture")
    monkeypatch.setattr(state.oauth_client, "redirect_uri", "https://example.invalid/oauth/callback")
    exchange = AsyncMock()
    monkeypatch.setattr(state.oauth_client._http, "post", exchange)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        body = {"config_id": "a", "containerId": "site"}
        denied = await client.post("/oauth/start", headers=HEADERS, json={**body, "container_id": "foreign"})
        assert denied.status_code == 401
        start = await client.post("/oauth/start", headers=HEADERS, json=body)
        assert start.status_code == 200
        nonce = parse_qs(urlsplit(start.json()["authorization_url"]).query)["state"][0]
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "replacement")
        callback = await client.get("/oauth/callback", params={"state": nonce, "site_id": 1, "code": "fixture"})
        assert callback.status_code == 400
        exchange.assert_not_called()


@pytest.mark.parametrize("case", ["valid", "foreign", "nested", "duplicate", "unscoped", "unprovisioned"])
async def test_restore_requires_explicit_managed_scope(monkeypatch, case):
    record = {"id": "a", "site_id": 1, "access_token": "fake", "refresh_token": "fake",
              "token_expires_at": "2099-01-01T00:00:00Z"}
    if case != "unscoped":
        record["containerId"] = "site"
    if case == "foreign":
        record["container_id"] = "other"
    if case == "nested":
        record["metadata"] = [{"container_id": None}]
    if case == "unprovisioned":
        monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
    raw = json.dumps({"schema_version": 1, "configs": [record]})
    if case == "duplicate":
        raw = raw.replace('"containerId":', '"containerId":"other","containerId":')
    state.config_store.path.write_text(raw)
    apply = AsyncMock()
    monkeypatch.setattr(state, "apply_config", apply)
    assert await state.restore_persisted_configs() == int(case == "valid")
    assert apply.await_count == int(case == "valid")
