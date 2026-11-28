from __future__ import annotations

import json
import os
import stat
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from hypothesis import given, strategies as st

from piphi_network_tesla_ev import app
from piphi_network_tesla_ev import app as exported_app
from piphi_network_tesla_ev.app import (
    _fake_transport,
    oauth_flows,
    registry,
    service,
)
from piphi_network_tesla_ev.fake_fleet import ACCOUNT_SUBJECT, PRODUCT_ID, VIN
from piphi_network_tesla_ev.oauth import OAuthError, OAuthFlowStore, OAuthSettings
from piphi_network_tesla_ev.persistence import RuntimeStore, TokenSet
from piphi_network_tesla_ev.security import REDACTED, redact
from piphi_network_tesla_ev.service import RequestBudgetExceeded, opaque_id
from piphi_network_tesla_ev.tesla import TeslaAPIError, resolve_fleet_api_base_url

TOKEN = "tesla-runtime-test-token"
HEADERS = {"X-PiPhi-Integration-Token": TOKEN}


@pytest.fixture(autouse=True)
def reset_runtime() -> None:
    service.data = {"schema_version": 1, "configs": {}, "budgets": {}, "backoff": {}}
    service.credentials.path.unlink(missing_ok=True)
    service._persist()
    registry.entries.clear()
    registry.state_snapshots.clear()
    registry.recent_events.clear()
    oauth_flows.clear()
    assert _fake_transport is not None
    _fake_transport.requests.clear()
    _fake_transport.failures.clear()
    _fake_transport.vehicle_state = "asleep"
    _fake_transport.hide_private = False
    _fake_transport.refresh_generation = 0
    _fake_transport.valid_refresh_token = "fixture-refresh-0"
    _fake_transport.valid_access_token = ""
    _fake_transport.revoked = False


@pytest.fixture
async def client() -> httpx.AsyncClient:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as value:
        yield value


async def authorize(client: httpx.AsyncClient, **options: object) -> tuple[str, str]:
    response = await client.post(
        "/oauth/start",
        headers=HEADERS,
        json={"region": "na", "include_location": False, "enable_wake": False, **options},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    query = parse_qs(urlparse(body["authorization_url"]).query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["state"] and query["code_challenge"]
    callback = await client.get(
        "/oauth/callback", params={"state": query["state"][0], "code": "fixture-code"}
    )
    assert callback.status_code == 200, callback.text
    return callback.json()["oauth_session"], body["flow_id"]


async def configure(client: httpx.AsyncClient, *, config_id: str = "account-1", **options: object) -> dict:
    session, _ = await authorize(client, **options)
    payload = {
        "id": config_id,
        "oauth_session": session,
        "region": "na",
        "include_location": False,
        "read_only": True,
        "enable_wake": False,
        **options,
    }
    response = await client.post("/config", headers=HEADERS, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def only_device(config_id: str = "account-1") -> str:
    return next(iter(service.configs[config_id]["vehicles"]))


def test_package_exports_fastapi_app() -> None:
    assert exported_app.title == "PiPhi Network Tesla EV"
    assert exported_app.version == "0.3.0"


@pytest.mark.anyio
async def test_only_health_and_oauth_callback_are_public_and_auth_fails_closed(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert (await client.get("/health")).status_code == 200
    for path in ("/state", "/entities", "/events", "/diagnostics", "/ui-config", "/docs", "/openapi.json"):
        assert (await client.get(path)).status_code == 401
    assert (await client.post("/config", json={})).status_code == 401
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
    assert (await client.get("/state")).status_code == 503


@pytest.mark.anyio
async def test_oauth_state_pkce_callback_is_single_use_and_code_verifier_reaches_transport(client: httpx.AsyncClient) -> None:
    started = (await client.post("/oauth/start", headers=HEADERS, json={"region": "na"})).json()
    query = parse_qs(urlparse(started["authorization_url"]).query)
    state = query["state"][0]
    first = await client.get("/oauth/callback", params={"state": state, "code": "fixture-code"})
    assert first.status_code == 200
    replay = await client.get("/oauth/callback", params={"state": state, "code": "fixture-code"})
    assert replay.status_code == 503
    token_request = next(item for item in _fake_transport.requests if item["path"] == "/oauth2/v3/token")
    assert "code_verifier=" in token_request["body"]
    assert "fixture-secret" in token_request["body"]
    assert "fixture-secret" not in first.text


def test_oauth_flows_are_bounded_and_expire() -> None:
    now = [100.0]
    flows = OAuthFlowStore(clock=lambda: now[0], ttl_seconds=10, max_flows=2)
    settings = OAuthSettings("id", "secret", "https://example.invalid/callback")
    first = flows.start(settings, region="na", include_location=False, enable_wake=False)
    flows.start(settings, region="na", include_location=False, enable_wake=False)
    flows.start(settings, region="na", include_location=False, enable_wake=False)
    old_state = parse_qs(urlparse(first["authorization_url"]).query)["state"][0]
    with pytest.raises(OAuthError, match="invalid_or_expired_state"):
        flows.consume_state(old_state)
    current = flows.start(settings, region="na", include_location=False, enable_wake=False)
    now[0] += 11
    state = parse_qs(urlparse(current["authorization_url"]).query)["state"][0]
    with pytest.raises(OAuthError, match="invalid_or_expired_state"):
        flows.consume_state(state)


@pytest.mark.anyio
async def test_setup_duplicate_account_stable_identity_and_removal(client: httpx.AsyncClient) -> None:
    configured = await configure(client)
    assert configured["metadata"]["vehicle_count"] == 1
    entity = (await client.get("/entities", headers=HEADERS)).json()["entities"][0]
    expected = opaque_id("vehicle", ACCOUNT_SUBJECT, PRODUCT_ID)
    assert entity["deviceId"] == expected
    duplicate_session, _ = await authorize(client)
    duplicate = await client.post(
        "/config", headers=HEADERS, json={"id": "account-2", "oauth_session": duplicate_session}
    )
    assert duplicate.status_code == 400
    removed = await client.post("/deconfigure", headers=HEADERS, json={"config_id": "account-1"})
    assert removed.json()["removed"] is True
    assert not service.configs
    assert service.credentials.load(opaque_id("account", ACCOUNT_SUBJECT)) is None


@pytest.mark.anyio
async def test_sleep_preserves_cached_last_good_without_live_or_wake(client: httpx.AsyncClient) -> None:
    await configure(client)
    device = only_device()
    state = await service.refresh("account-1", device)
    assert state["vehicleState"] == "asleep"
    assert state["batteryLevel"] == 74
    assert state["dataQuality"] == "cached"
    paths = [item["path"] for item in _fake_transport.requests]
    assert f"/api/1/vehicles/{VIN}/vehicle_data_cached" in paths
    assert f"/api/1/vehicles/{VIN}/vehicle_data" not in paths
    assert f"/api/1/vehicles/{VIN}/wake_up" not in paths


@pytest.mark.anyio
async def test_live_location_is_opt_in_minimized_and_shared_privacy_fails_closed(client: httpx.AsyncClient) -> None:
    _fake_transport.hide_private = True
    await configure(client, include_location=True)
    device = only_device()
    _fake_transport.vehicle_state = "online"
    state = await service.refresh("account-1", device, force_live=True)
    assert state["includeLocation"] is False
    request = next(item for item in _fake_transport.requests if item["path"].endswith("/vehicle_data"))
    assert "location_data" not in request["query"]["endpoints"]
    response = await client.get("/state", headers=HEADERS)
    assert VIN not in response.text and "33.4" not in response.text


@pytest.mark.anyio
async def test_rotating_refresh_is_atomic_and_401_retries_only_safe_read(client: httpx.AsyncClient) -> None:
    await configure(client)
    config = service.configs["account-1"]
    account_ref = config["account_ref"]
    tokens, vehicles = service.credentials.load(account_ref) or (None, None)
    assert tokens is not None and vehicles is not None
    service.credentials.save(account_ref, replace(tokens, expires_at=0), vehicles)
    device = only_device()
    await service.refresh("account-1", device)
    rotated, _ = service.credentials.load(account_ref) or (None, None)
    assert rotated is not None and rotated.refresh_token != tokens.refresh_token
    generation = _fake_transport.refresh_generation
    _fake_transport.inject(f"/api/1/vehicles/{VIN}", 401, {"error": "expired"})
    await service.refresh("account-1", device)
    assert _fake_transport.refresh_generation == generation + 1


@pytest.mark.anyio
async def test_403_fails_closed_429_retry_after_is_durable_and_last_good_survives(client: httpx.AsyncClient) -> None:
    await configure(client)
    device = only_device()
    good = await service.refresh("account-1", device)
    _fake_transport.inject(f"/api/1/vehicles/{VIN}", 403, {"error": "forbidden"})
    with pytest.raises(TeslaAPIError, match="scope_or_consent_denied"):
        await service.refresh("account-1", device)
    degraded = service.configs["account-1"]["vehicles"][device]
    assert degraded["batteryLevel"] == good["batteryLevel"]
    assert degraded["stale"] is True
    _fake_transport.inject(
        f"/api/1/vehicles/{VIN}", 429, {"error": "rate limited"}, {"Retry-After": "120"}
    )
    with pytest.raises(TeslaAPIError, match="rate_limited"):
        await service.refresh("account-1", device)
    calls = len(_fake_transport.requests)
    with pytest.raises(RequestBudgetExceeded, match="retry_after_active"):
        await service.refresh("account-1", device)
    assert len(_fake_transport.requests) == calls
    restarted = RuntimeStore(service.runtime_store.path).load()
    assert restarted["backoff"] == service.data["backoff"]


@pytest.mark.anyio
async def test_transactional_reconfigure_and_reauth_mismatch_do_not_replace_active_account(client: httpx.AsyncClient) -> None:
    await configure(client)
    before = json.loads(json.dumps(service.configs["account-1"]))
    _fake_transport.inject("/api/1/vehicles", 500, {"error": "outage"})
    failed = await client.post(
        "/config", headers=HEADERS, json={"id": "account-1", "include_location": True}
    )
    assert failed.status_code == 500
    assert service.configs["account-1"] == before
    tokens, _ = service.credentials.load(before["account_ref"]) or (None, None)
    assert tokens is not None
    with pytest.raises(ValueError, match="account mismatch"):
        await service.configure(
            config_id="account-1",
            tokens=replace(tokens, subject="different-account"),
            options_payload=before,
            reauth_config_id="account-1",
        )
    assert service.configs["account-1"] == before


@pytest.mark.anyio
async def test_bounded_confirmed_wake_action_status_and_restart_checkpoint(client: httpx.AsyncClient) -> None:
    await configure(client, read_only=False, enable_wake=True)
    device = only_device()
    denied = await client.post(
        "/command",
        headers={**HEADERS, "X-PiPhi-Idempotency-Key": "wake-denied"},
        json={"command": "wake_up", "config_id": "account-1", "device_id": device, "params": {}},
    )
    assert denied.status_code == 400
    success = await client.post(
        "/command",
        headers={**HEADERS, "X-PiPhi-Idempotency-Key": "wake-success"},
        json={"command": "wake_up", "config_id": "account-1", "device_id": device, "params": {"confirm_wake": True}},
    )
    assert success.status_code == 200, success.text
    assert success.json()["status"] == "succeeded"
    assert service.configs["account-1"]["vehicles"][device]["lastAction"]["status"] == "succeeded"
    service.configs["account-1"]["vehicles"][device]["lastAction"] = {"status": "running"}
    service._persist()
    restored = RuntimeStore(service.runtime_store.path).load()
    assert restored["configs"]["account-1"]["vehicles"][device]["lastAction"] == {
        "status": "interrupted", "errorCategory": "runtime_restarted"
    }


@pytest.mark.anyio
async def test_revocation_removes_local_tokens_and_returns_official_consent_url(client: httpx.AsyncClient) -> None:
    await configure(client)
    response = await client.post(
        "/oauth/revoke", headers=HEADERS, json={"config_id": "account-1", "return_url": "https://piphi.io/done"}
    )
    assert response.status_code == 200
    assert response.json()["local_credentials_removed"] is True
    assert response.json()["provider_revocation_url"].startswith("https://auth.tesla.com/user/revoke/consent?")
    assert not service.configs


def test_endpoint_allowlist_and_private_persistence_permissions() -> None:
    assert resolve_fleet_api_base_url("na").startswith("https://fleet-api.prd.na")
    with pytest.raises(ValueError, match="overrides"):
        resolve_fleet_api_base_url("na", "https://attacker.invalid")
    assert stat.S_IMODE(service.runtime_store.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(service.runtime_store.path.parent.stat().st_mode) == 0o700


@given(st.text(min_size=1), st.text(min_size=1), st.text(min_size=1))
def test_identity_property_is_stable_opaque_and_account_scoped(subject: str, product: str, other_subject: str) -> None:
    first = opaque_id("vehicle", subject, product)
    assert first == opaque_id("vehicle", subject, product)
    assert first.startswith("tesla-vehicle-") and len(first) == len("tesla-vehicle-") + 24
    if len(subject) >= 8:
        assert subject not in first
    if len(product) >= 8:
        assert product not in first
    if other_subject != subject:
        assert first != opaque_id("vehicle", other_subject, product)


@given(st.text(alphabet=st.characters(categories=("L", "N")), min_size=8, max_size=80))
def test_recursive_redaction_property_removes_sensitive_values_at_any_depth(canary: str) -> None:
    payload = {
        "safe": [{"vin": canary, "nested": {"refreshToken": canary}}],
        "message": f"authorization={canary}",
        "location": {"latitude": canary, "longitude": canary},
        "speedMph": canary,
        "headingDegrees": canary,
    }
    rendered = json.dumps(redact(payload, secrets=(canary,)))
    assert canary not in rendered
    assert REDACTED in rendered


@given(
    limit=st.integers(min_value=1, max_value=20),
    attempts=st.integers(min_value=0, max_value=40),
)
def test_request_budget_property_never_admits_more_than_limit(limit: int, attempts: int) -> None:
    service.data = {"schema_version": 1, "configs": {}, "budgets": {}, "backoff": {}}
    config = {
        "account_ref": "property-account",
        "request_budget_per_day": limit,
        "cached_data_budget_per_day": 500,
        "live_data_budget_per_day": 60,
        "wake_budget_per_day": 3,
        "wake_cooldown_minutes": 10,
    }
    admitted = 0
    for _ in range(attempts):
        try:
            service._reserve(config, "vehicle", "summary")
        except RequestBudgetExceeded:
            pass
        else:
            admitted += 1
    assert admitted == min(limit, attempts)
