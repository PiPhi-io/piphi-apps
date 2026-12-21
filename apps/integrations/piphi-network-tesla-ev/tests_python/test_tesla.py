from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from hypothesis import example, given, settings, strategies as st

from piphi_network_tesla_ev import app
from piphi_network_tesla_ev import app as exported_app
from piphi_network_tesla_ev.app import (
    oauth_flows,
    registry,
    service,
)
from fake_fleet import ACCOUNT_SUBJECT, PRODUCT_ID, VIN, FakeFleetTransport
from piphi_network_tesla_ev.oauth import OAuthError, OAuthFlowStore, OAuthSettings
from piphi_network_tesla_ev.persistence import RuntimeStore, TokenSet
from piphi_network_tesla_ev.security import REDACTED, redact
from piphi_network_tesla_ev.service import RequestBudgetExceeded, TeslaService, opaque_id
from piphi_network_tesla_ev.tesla import TeslaAPIError, resolve_fleet_api_base_url

TOKEN = "tesla-runtime-test-token"
HEADERS = {"X-PiPhi-Integration-Token": TOKEN}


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


def restart_service() -> TeslaService:
    return TeslaService(
        credentials=service.credentials,
        runtime_store=service.runtime_store,
        client_factory=service.client_factory,
        oauth_factory=service.oauth_factory,
    )


async def test_compatible_volume_restores_without_provider_access(client, _fake_transport):
    session, _ = await authorize(client)
    tokens, _ = oauth_flows.consume_session(session)
    compatible = replace(tokens, subject="other-subject", refresh_token="other-refresh")
    await service.configure(config_id="ordinary", tokens=compatible, options_payload={})
    calls = len(_fake_transport.requests)
    restored = restart_service()
    assert restored.configs == service.configs
    assert len(_fake_transport.requests) == calls


@pytest.mark.parametrize("damage", ["missing_runtime", "missing_claims", "missing_owner"])
async def test_unowned_credentials_quarantined_without_rewriting(client, monkeypatch, _fake_transport, damage):
    session, _ = await authorize(client)
    tokens, _ = oauth_flows.consume_session(session)
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "original")
    compatible = replace(tokens, subject="ordinary", refresh_token="synthetic")
    await service.configure(config_id="ordinary", tokens=compatible, options_payload={})
    if damage == "missing_runtime":
        service.runtime_store.path.unlink()
    else:
        data = service.runtime_store.load()
        if damage == "missing_owner":
            del data["owner"]
        else:
            data["configs"] = {}
        service.runtime_store.save(data)
    paths = (service.credentials.path, service.runtime_store.path)
    before = [path.read_bytes() if path.exists() else None for path in paths]
    calls = len(_fake_transport.requests)
    with pytest.raises(RuntimeError, match="quarantined"):
        restart_service()
    assert [path.read_bytes() if path.exists() else None for path in paths] == before
    assert len(_fake_transport.requests) == calls


async def test_orphan_cannot_be_reclaimed_or_deleted_alongside_proven_sibling(client, monkeypatch, _fake_transport):
    session, _ = await authorize(client)
    tokens, _ = oauth_flows.consume_session(session)
    compatible = replace(tokens, subject="ordinary", refresh_token="synthetic")
    await service.configure(config_id="lost", tokens=compatible, options_payload={})
    await service.configure(config_id="sibling", tokens=replace(compatible, subject="sibling"), options_payload={})
    data = service.runtime_store.load()
    ref = data["configs"].pop("lost")["account_ref"]
    service.runtime_store.save(data)
    before = service.credentials.load(ref)
    calls = len(_fake_transport.requests)
    restored = restart_service()
    monkeypatch.setattr(import_module("piphi_network_tesla_ev.app"), "service", restored)
    assert set((await client.get("/state", headers=HEADERS)).json()["entries"]) == {"sibling"}
    envelope = {"config_id": "lost", "config": {"id": "lost", "config_id": "lost"}}
    assert (await client.post("/deconfigure", headers=HEADERS, json=envelope)).status_code == 503
    assert (await client.post("/config/sync", headers=HEADERS, json={"configs": []})).status_code == 503
    assert set(restored.configs) == {"sibling"}
    with pytest.raises(ValueError, match="unclaimed"):
        await restored.configure(config_id="new", tokens=compatible, options_payload={})
    sibling = await client.post("/deconfigure", headers=HEADERS, json={"config_id": "sibling"})
    assert sibling.json()["removed"] is True
    assert restored.credentials.load(ref) == before
    assert len(_fake_transport.requests) == calls


async def test_failed_intent_save_survives_restart_with_separate_barrier(client, monkeypatch):
    session, _ = await authorize(client)
    tokens, _ = oauth_flows.consume_session(session)
    compatible = replace(tokens, subject="ordinary", refresh_token="synthetic")
    await service.configure(config_id="one", tokens=compatible, options_payload={})
    await service.configure(config_id="two", tokens=replace(compatible, subject="sibling"), options_payload={})
    ref = service.configs["one"]["account_ref"]
    before = service.credentials.path.read_bytes()
    envelope = {"config_id": "one", "config": {"config_id": "one", "id": "one"}}

    def fail(value):
        raise OSError("runtime write unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(service.runtime_store, "save", fail)
        assert (await client.post("/deconfigure", headers=HEADERS, json=envelope)).status_code == 503
    assert service.credentials.path.read_bytes() == before
    restored = restart_service()
    assert set(restored.configs) == {"two"}
    monkeypatch.setattr(import_module("piphi_network_tesla_ev.app"), "service", restored)
    assert (await client.post("/deconfigure", headers=HEADERS, json=envelope)).json()["removed"] is True
    assert restored.credentials.load(ref) is None
    assert set(restart_service().configs) == {"two"}


async def test_volume_wide_write_failure_does_not_claim_durable_removal(client, monkeypatch):
    session, _ = await authorize(client)
    tokens, _ = oauth_flows.consume_session(session)
    compatible = replace(tokens, subject="ordinary", refresh_token="synthetic")
    await service.configure(config_id="one", tokens=compatible, options_payload={})
    before = [store.path.read_bytes() for store in (service.runtime_store, service.credentials)]
    envelope = {"config_id": "one", "config": {"id": "one", "config_id": "one"}}

    def fail(*args):
        raise OSError("private volume path")

    with monkeypatch.context() as patch:
        patch.setattr(import_module("piphi_network_tesla_ev.persistence"), "_atomic_write", fail)
        response = await client.post("/deconfigure", headers=HEADERS, json=envelope)
        assert response.status_code == 503 and "not confirmed" in response.text
        assert "private volume path" not in response.text
        assert not service.configs
    assert [store.path.read_bytes() for store in (service.runtime_store, service.credentials)] == before
    # No durable evidence exists to distinguish this disk from a normal active one.
    assert set(restart_service().configs) == {"one"}
    assert (await client.post("/deconfigure", headers=HEADERS, json=envelope)).json()["removed"] is True
    assert not restart_service().configs


@pytest.mark.parametrize("fault", ["credentials", "not_deleted", "final_save"])
@pytest.mark.parametrize("recreate", [False, True])
async def test_core_removal_retries_inactive_target(client, monkeypatch, _fake_transport, fault, recreate):
    module = import_module("piphi_network_tesla_ev.app")
    session, _ = await authorize(client)
    tokens, _ = oauth_flows.consume_session(session)
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "owner")
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", "installed")
    headers = {**HEADERS, "X-Container-Id": "owner"}
    for key in ("one", "two"):
        compatible = replace(tokens, subject=key, refresh_token="synthetic-" + key)
        config = await service.configure(config_id=key, tokens=compatible, options_payload={})
        module._sync_registry(key)
        service.data["budgets"][config["account_ref"] + ":day"] = {"requests": 1}
        service.data["backoff"][config["account_ref"] + ":live"] = 123
    service._persist()
    ref = service.configs["one"]["account_ref"]
    other = service.configs["two"]["account_ref"]
    item = {"config_id": "one", "id": "one", "container_id": "owner", "integration_id": "installed"}
    envelope = {"config_id": "one", "config": item}
    calls = len(_fake_transport.requests)

    def fail(*args):
        raise OSError("private storage detail")

    save = service.runtime_store.save

    def fail_after_delete(value):
        if service.credentials.load(ref) is None:
            fail()
        save(value)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test", headers=headers
    ) as api:
        with monkeypatch.context() as patch:
            if fault == "credentials":
                patch.setattr(service.credentials, "remove", fail)
            elif fault == "not_deleted":
                patch.setattr(service.credentials, "remove", lambda ref: False)
            else:
                patch.setattr(service.runtime_store, "save", fail_after_delete)
            failed = await api.post("/deconfigure", json=envelope)
        assert failed.status_code >= 500 and "private storage detail" not in failed.text
        assert registry.get("one") is None and "one" not in registry.state_snapshots
        with monkeypatch.context() as patch:
            patch.setenv("PIPHI_CONTAINER_ID", "replacement")
            with pytest.raises(RuntimeError, match="quarantined"):
                restart_service()
        if recreate:
            monkeypatch.setattr(module, "service", restart_service())
        current = module.service
        assert set(current.configs) == {"two"}
        assert (current.credentials.load(ref) is None) == (fault == "final_save")
        assert (await api.post("/config", json={"id": "one"})).status_code == 400
        for key, subject in (("one", "different"), ("new", "one")):
            with pytest.raises(ValueError, match="pending"):
                await current.configure(config_id=key, tokens=replace(tokens, subject=subject), options_payload={})
        retry = await api.post("/deconfigure", json=envelope)
        assert retry.status_code == 200 and retry.json()["removed"] is True
        assert failed.status_code == 503
        assert (await api.post("/deconfigure", json=envelope)).json()["removed"] is False
    restored = restart_service()
    assert set(restored.configs) == {"two"}
    assert restored.credentials.load(ref) is None and restored.credentials.load(other) is not None
    assert set(restored.data["budgets"]) == {other + ":day"}
    assert set(restored.data["backoff"]) == {other + ":live"}
    assert len(_fake_transport.requests) == calls


async def test_failed_removal_intent_keeps_private_store_and_snapshot_can_retry(client, monkeypatch):
    await configure(client)
    account = service.configs["account-1"]["account_ref"]
    before = service.credentials.path.read_bytes()

    def fail(value):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(service.runtime_store, "save", fail)
        failed = await client.post("/config/sync", headers=HEADERS, json={"configs": []})
        assert failed.status_code == 503
    assert service.credentials.path.read_bytes() == before
    retry = await client.post("/config/sync", headers=HEADERS, json={"configs": []})
    assert retry.json()["removed_config_ids"] == ["account-1"]
    assert service.credentials.load(account) is None
    assert not restart_service().configs


async def test_core_removal_after_process_restart(client, monkeypatch):
    session, _ = await authorize(client)
    tokens, _ = oauth_flows.consume_session(session)
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "owner")
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", "installed")
    config = await service.configure(
        config_id="one", tokens=replace(tokens, subject="one", refresh_token="synthetic"), options_payload={}
    )
    envelope = {
        "config_id": "one",
        "config": {"id": "one", "config_id": "one", "container_id": "owner", "integration_id": "installed"},
    }
    headers = {**HEADERS, "X-Container-Id": "owner"}

    def fail(account):
        raise OSError("storage unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(service.credentials, "remove", fail)
        assert (await client.post("/deconfigure", headers=headers, json=envelope)).status_code == 503

    # Import the production app from scratch, including startup registry publication.
    script = """
import asyncio, json, sys
import httpx
from piphi_network_tesla_ev.app import app, registry, service

async def retry():
    assert not registry.ids() and not service.configs
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/deconfigure", **json.load(sys.stdin))
        assert response.status_code == 200 and response.json()["removed"] is True

asyncio.run(retry())
"""
    subprocess.run(
        [sys.executable, "-B", "-c", script],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
        input=json.dumps({"headers": headers, "json": envelope}), text=True, timeout=20, check=True,
    )
    restored = restart_service()
    assert not restored.configs and not restored.pending_removals
    assert restored.credentials.load(config["account_ref"]) is None


async def test_core_removal_rejects_conflicting_owner_or_target(client, monkeypatch):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "owner")
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", "installed")
    monkeypatch.setitem(HEADERS, "X-Container-Id", "owner")
    await configure(client)
    before = [store.path.read_bytes() for store in (service.runtime_store, service.credentials)]
    for bad in ({"id": "other"}, {"configId": "other"}, {"container_id": "foreign"}, {"integrationId": "other"}):
        payload = {"config_id": "account-1", "config": {"config_id": "account-1", **bad}}
        assert (await client.post("/deconfigure", headers=HEADERS, json=payload)).status_code in (400, 401)
    conflict = {"container_id": "foreign", "configs": []}
    assert (await client.post("/config/sync", headers=HEADERS, json=conflict)).status_code in (400, 401)
    assert [store.path.read_bytes() for store in (service.runtime_store, service.credentials)] == before


@pytest.mark.parametrize("missing", [None, "credentials", "runtime_store"])
async def test_legacy_simulated_volume_is_quarantined_in_place(client, _fake_transport, missing):
    await configure(client)
    if missing:
        getattr(service, missing).path.unlink()
    paths = [service.credentials.path, service.runtime_store.path]
    before = {p: p.read_bytes() if p.exists() else None for p in paths}
    calls = len(_fake_transport.requests)
    with pytest.raises(RuntimeError, match="quarantined") as error:
        restart_service()
    assert ACCOUNT_SUBJECT not in str(error.value)
    assert {p: p.read_bytes() if p.exists() else None for p in paths} == before
    assert len(_fake_transport.requests) == calls


@pytest.mark.parametrize("payload", [
    {}, {"configs": None}, {"configs": {}}, {"configs": [None]},
    {"configs": [{"id": "account-1", "include_location": True}, "bad"]},
    {"configs": [{"id": "account-1", "include_location": True}, {}]},
    {"configs": [{"id": "account-1"}, {"id": "other", "wake_budget_per_day": -1}]},
    {"configs": [{"id": "account-1"}, {"configId": "account-1"}]},
    {"configs": [{"id": "other", "configId": "account-1"}]},
    {"configs": [{"id": "account-1", "enable_wake": "true"}]},
    {"configs": [{"id": "account-1", "enable_wake": True}]},
    {"configs": [{"id": "other", "wake_budget_per_day": 1.5}]},
    {"configs": [{"id": "other", "request_budget_per_day": True}]},
    {"configs": [{"id": "other", "region": None}]},
])
async def test_bad_snapshot_has_no_side_effects(client, _fake_transport, payload):
    await configure(client)
    before = [store.path.read_bytes() for store in (service.runtime_store, service.credentials)]
    calls = len(_fake_transport.requests)
    response = await client.post("/configs/sync", headers=HEADERS, json=payload)
    assert response.status_code == 400
    assert len(_fake_transport.requests) == calls
    assert not service.configs["account-1"]["include_location"]
    assert "account-1" in registry.entries
    assert [store.path.read_bytes() for store in (service.runtime_store, service.credentials)] == before


async def test_explicit_empty_snapshot_removes_account(client):
    await configure(client)
    account = service.configs["account-1"]["account_ref"]
    response = await client.post("/config/sync", headers=HEADERS, json={"configs": []})
    assert response.json()["removed_config_ids"] == ["account-1"]
    assert service.credentials.load(account) is None


@pytest.mark.parametrize("change", [
    {"read_only": True}, {"enable_wake": False}, {"read_only": 0}, {"enable_wake": 1},
    {"reauth_required": True}, {"vehicles": {}}, {"account_ref": "other"},
])
async def test_queued_wake_rechecks_current_policy_and_target(client, _fake_transport, change):
    await configure(client, read_only=False, enable_wake=True)
    device = only_device()
    config = service.configs["account-1"]
    calls = len(_fake_transport.requests)
    async with service.locks[config["account_ref"]]:
        wake = asyncio.create_task(service.wake("account-1", device, confirmed=True, action_id="queued"))
        await asyncio.sleep(0)
        service.configs["account-1"] = {**config, **change}
    with pytest.raises(ValueError):
        await wake
    assert len(_fake_transport.requests) == calls
    assert not service.data["budgets"]
    assert not config["vehicles"][device].get("lastAction")


async def test_wake_rejects_revoked_command_scope_before_dispatch(client, _fake_transport):
    await configure(client, read_only=False, enable_wake=True)
    account = service.configs["account-1"]["account_ref"]
    tokens, _ = service.credentials.load(account)
    service.credentials.save_tokens(account, replace(tokens, scope=tuple(s for s in tokens.scope if s != "vehicle_cmds")))
    calls = len(_fake_transport.requests)
    with pytest.raises(ValueError):
        await service.wake("account-1", only_device(), confirmed=True, action_id="no-scope")
    assert len(_fake_transport.requests) == calls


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
async def test_oauth_state_pkce_callback_is_single_use_and_code_verifier_reaches_transport(client: httpx.AsyncClient, _fake_transport: FakeFleetTransport) -> None:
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
async def test_state_refresh_receipts_do_not_relabel_last_good(client, _fake_transport):
    await configure(client)
    device = only_device()

    async def refresh(request_id):
        response = await client.get("/state", headers=HEADERS, params={
            "refresh": True, "refresh_request_id": request_id,
        })
        assert response.status_code == 200
        body = response.json()
        assert body["refresh"]["request_id"] == request_id
        return body["refresh"], body["entries"]["account-1"]["vehicles"][device]

    receipt, good = await refresh("cached")
    assert receipt["performed"] is True and receipt["status"] == "refreshed"
    assert receipt["observed_at"] == good["lastRefreshAt"]
    assert receipt["source"] == "vehicle_data_cached" and good["stale"]
    _fake_transport.clock.advance(60)
    path = f"/api/1/vehicles/{VIN}/vehicle_data_cached"
    _fake_transport.inject(path, 200, {"response": {"charge_state": {"battery_level": 7}}})
    receipt, retained = await refresh("undated")
    assert receipt["performed"] is False and receipt["status"] == "last_known"
    assert "observed_at" not in receipt and retained["batteryLevel"] == good["batteryLevel"]
    _fake_transport.vehicle_state = "disconnected"
    _fake_transport.inject(path, 500, {"error": "outage"})
    receipt, failed = await refresh("failed")
    assert receipt["performed"] is False and receipt["status"] == "failed"
    assert failed["stale"] and failed["vehicleState"] == "disconnected"
    assert failed["lastRefreshAt"] == good["lastRefreshAt"]
    assert not any(item["path"].endswith("/wake_up") for item in _fake_transport.requests)


@pytest.mark.anyio
async def test_sleep_preserves_cached_last_good_without_live_or_wake(client: httpx.AsyncClient, _fake_transport: FakeFleetTransport) -> None:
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
@pytest.mark.parametrize("case,live", [
    ("absent", False), ("invalid", False), ("future", False),
    ("historical", False), ("expired", False), ("boundary", True), ("current", True),
])
async def test_forced_first_refresh_requires_current_online_evidence(client, _fake_transport, case, live):
    await configure(client, include_location=True)
    device = only_device()
    account = service.configs["account-1"]
    assert "vehicleState" not in account["vehicles"][device]["sampleTimes"]
    now = int(_fake_transport.clock.time() * 1000)
    stamps = {"invalid": str(now), "future": now + 1, "historical": 1_000_000_000_000,
              "expired": now - 600_001, "boundary": now - 600_000, "current": now}
    path = f"/api/1/vehicles/{VIN}"
    summary = {"state": "online"}
    if case in stamps:
        summary["timestamp"] = stamps[case]
    _fake_transport.vehicle_state = "online"
    _fake_transport.inject(path, 200, {"response": summary})
    _fake_transport.inject(path + "/vehicle_data_cached", 200, {"response": {
        "charge_state": {"timestamp": now, "battery_level": 70},
        "drive_state": {"timestamp": now, "latitude": 33.4, "longitude": -84.4},
    }})
    before = len(_fake_transport.requests)
    response = await client.post("/command", headers={
        **HEADERS, "X-PiPhi-Idempotency-Key": "forced-first-" + case,
    }, json={"config_id": "account-1", "device_id": device, "command": "refresh",
             "params": {"force_live": True}})
    assert response.status_code == 200
    result = response.json()
    assert not result["replayed"]
    source = "vehicle_data" if live else "vehicle_data_cached"
    assert [(req["method"], req["path"]) for req in _fake_transport.requests[before:]] == [
        ("GET", path), ("GET", path + "/" + source),
    ]
    assert result["refreshOutcome"] == ("fresh" if live else "cached")
    assert result["state"]["source"] == source and result["state"]["stale"] is not live
    assert result["state"]["includeLocation"] is live
    assert service.budget_counters(account)["live"] == int(live)
    assert service.budget_counters(account)["cached"] == int(not live)
    if not live:
        assert account["vehicles"][device]["latitude"] is None
        assert account["vehicles"][device]["longitude"] is None


@pytest.mark.anyio
async def test_forced_refresh_rechecks_summary_before_retry(client, _fake_transport, monkeypatch):
    await configure(client)
    path = f"/api/1/vehicles/{VIN}"
    _fake_transport.vehicle_state = "online"
    _fake_transport.inject(path, 200, {"response": {
        "state": "online", "timestamp": int(_fake_transport.clock.time() * 1000) - 599_000,
    }})
    _fake_transport.inject(path + "/vehicle_data", 401, {"error": "expired"})
    rotate = service._refresh_tokens

    async def delayed_rotation(*args):
        _fake_transport.clock.advance(2)
        return await rotate(*args)

    monkeypatch.setattr(service, "_refresh_tokens", delayed_rotation)
    state = await service.refresh("account-1", only_device(), force_live=True)
    paths = [req["path"] for req in _fake_transport.requests if req["path"].startswith(path)]
    assert paths == [path, path + "/vehicle_data", path + "/vehicle_data_cached"]
    assert state["dataQuality"] == "cached" and state["stale"]


@pytest.mark.anyio
async def test_live_location_is_opt_in_minimized_and_shared_privacy_fails_closed(client: httpx.AsyncClient, _fake_transport: FakeFleetTransport) -> None:
    _fake_transport.hide_private = True
    await configure(client, include_location=True)
    device = only_device()
    _fake_transport.vehicle_state = "online"
    _fake_transport.inject(f"/api/1/vehicles/{VIN}", 200, {"response": {
        "state": "online", "timestamp": int(_fake_transport.clock.time() * 1000),
    }})
    state = await service.refresh("account-1", device, force_live=True)
    assert state["includeLocation"] is False
    request = next(item for item in _fake_transport.requests if item["path"].endswith("/vehicle_data"))
    assert "location_data" not in request["query"]["endpoints"]
    response = await client.get("/state", headers=HEADERS)
    assert VIN not in response.text and "33.4" not in response.text


@pytest.mark.anyio
async def test_rotating_refresh_is_atomic_and_401_retries_only_safe_read(client: httpx.AsyncClient, _fake_transport: FakeFleetTransport) -> None:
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
async def test_403_fails_closed_429_retry_after_is_durable_and_last_good_survives(client: httpx.AsyncClient, _fake_transport: FakeFleetTransport) -> None:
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
async def test_transactional_reconfigure_and_reauth_mismatch_do_not_replace_active_account(client: httpx.AsyncClient, _fake_transport: FakeFleetTransport) -> None:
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


async def configure_restorable_wake(client):
    session, _ = await authorize(client, enable_wake=True)
    tokens, _ = oauth_flows.consume_session(session)
    await service.configure(
        config_id="account-1", tokens=replace(tokens, subject="wake-test", refresh_token="synthetic"),
        options_payload={"read_only": False, "enable_wake": True},
    )
    return only_device()


@pytest.mark.anyio
@pytest.mark.parametrize("case", [
    "undated", "archival", "future", "malformed", "pre_command", "replayed",
    "wrong_vin", "wrong_product", "cached_online", "regressed", "post_failure", "read_failure",
    "missing_vin", "empty_vin", "missing_product",
])
async def test_wake_requires_new_targeted_online_readback(client, _fake_transport, case):
    peer = _fake_transport
    path = f"/api/1/vehicles/{VIN}"
    device = await configure_restorable_wake(client)
    now = int(peer.clock.time() * 1000)
    online = {"vin": VIN, "id_s": PRODUCT_ID, "state": "online"}
    if case in {"cached_online", "regressed"}:
        peer.inject(path, 200, {"response": {**online, "timestamp": now - 100}})
        assert (await service.refresh("account-1", device))["online"]
    sample = {
        "post_failure": {}, "read_failure": {},
        "undated": {}, "archival": {"timestamp": now - 86400000},
        "future": {"timestamp": now + 15000}, "malformed": {"timestamp": str(now)},
        "pre_command": {"timestamp": now - 1}, "replayed": {"timestamp": now},
        "wrong_vin": {"vin": VIN[:-1] + "2", "timestamp": now + 1000},
        "wrong_product": {"id_s": "other", "timestamp": now + 1000},
        "missing_vin": {"timestamp": now + 1000}, "empty_vin": {"vin": "", "timestamp": now + 1000},
        "missing_product": {"timestamp": now + 1000},
        "cached_online": {"timestamp": now - 100}, "regressed": {"timestamp": now + 1000},
    }[case]
    response = {"response": {**online, **sample}}
    peer.requests.clear()
    if case == "missing_vin":
        del response["response"]["vin"]
    if case == "missing_product":
        del response["response"]["id_s"]
    ack = {"response": online} if case.endswith(("_vin", "_product")) or case == "regressed" else response
    peer.inject(path + "/wake_up", 503 if case == "post_failure" else 200, ack)
    if case == "regressed":
        peer.inject(path, 200, {"response": {**online, "state": "asleep", "timestamp": now + 5000}})
    for _ in range(6):
        peer.inject(path, 503 if case == "read_failure" else 200, response)
    with pytest.raises(TeslaAPIError) as error:
        await service.wake("account-1", device, confirmed=True, action_id="unverified")
    assert not error.value.retryable
    assert error.value.category == ("vendor_unavailable" if case.endswith("_failure") else "wake_timeout")
    restored = restart_service().configs["account-1"]["vehicles"][device]
    assert restored["lastCommandAt"] is None
    assert restored["lastAction"]["id"] == "unverified"
    assert restored["lastAction"]["status"] == "failed"
    assert restored["lastAction"]["errorCategory"] == error.value.category
    if case == "regressed":
        assert restored["vehicleState"] == "asleep" and restored["online"] is False
        assert restored["sampleTimes"]["online"] == now + 5000
        assert restored["batteryLevel"] == 74 and restored["sampleTimes"]["batteryLevel"] == now
        assert restored["stale"] and "batteryLevel" in restored["retainedFields"]
    if case == "cached_online":
        assert restored["online"] and restored["sampleTimes"]["online"] == now - 100
    reads = {"post_failure": 0, "read_failure": 1}.get(case, 6)
    assert [(r["method"], r["path"]) for r in peer.requests] == [
        ("POST", path + "/wake_up"), *[("GET", path)] * reads,
    ]


@pytest.mark.anyio
async def test_cancelled_wake_checkpoints_interruption_without_replay(client, _fake_transport, monkeypatch):
    device = await configure_restorable_wake(client)
    peer = _fake_transport
    path = f"/api/1/vehicles/{VIN}"
    peer.requests.clear()
    peer.inject(path, 200, {"response": {
        "vin": VIN, "id_s": PRODUCT_ID, "state": "asleep", "timestamp": int(peer.clock.time() * 1000) + 1,
    }})
    waiting = asyncio.Event()

    async def pause(seconds):
        peer.clock.advance(seconds)
        if len(peer.requests) == 2:
            waiting.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(peer.clock, "sleep", pause)
    task = asyncio.create_task(service.wake("account-1", device, confirmed=True, action_id="cancelled"))
    await asyncio.wait_for(waiting.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    state = service.configs["account-1"]["vehicles"][device]
    assert state["lastAction"]["status"] == "interrupted"
    assert state["lastAction"]["id"] == "cancelled" and state["lastCommandAt"] is None
    assert state["vehicleState"] == "asleep"
    assert restart_service().configs["account-1"]["vehicles"][device] == state
    assert [(r["method"], r["path"]) for r in peer.requests] == [("POST", path + "/wake_up"), ("GET", path)]


@pytest.mark.anyio
async def test_bounded_confirmed_wake_action_status_and_restart_checkpoint(client: httpx.AsyncClient, _fake_transport) -> None:
    await configure(client, read_only=False, enable_wake=True)
    device = only_device()
    denied = await client.post(
        "/command",
        headers={**HEADERS, "X-PiPhi-Idempotency-Key": "wake-denied"},
        json={"command": "wake_up", "config_id": "account-1", "device_id": device, "params": {}},
    )
    assert denied.status_code == 400
    path = f"/api/1/vehicles/{VIN}"
    _fake_transport.requests.clear()
    now = int(_fake_transport.clock.time() * 1000)
    _fake_transport.inject(path, 200, {"response": {"vin": VIN, "id_s": PRODUCT_ID, "state": "online"}})
    success = await client.post(
        "/command",
        headers={**HEADERS, "X-PiPhi-Idempotency-Key": "wake-success"},
        json={"command": "wake_up", "config_id": "account-1", "device_id": device, "params": {"confirm_wake": True}},
    )
    assert success.status_code == 200, success.text
    assert success.json()["status"] == "succeeded"
    assert [(r["method"], r["path"]) for r in _fake_transport.requests] == [
        ("POST", path + "/wake_up"), ("GET", path), ("GET", path),
    ]
    assert service.runtime_store.load()["configs"]["account-1"]["vehicles"][device]["sampleTimes"]["online"] == now + 20000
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
@example(canary="speedMph")
@example(canary="redacted")
def test_recursive_redaction_property_removes_sensitive_values_at_any_depth(canary: str) -> None:
    payload = {
        "safe": [{"vin": canary, "nested": {"refreshToken": canary}}],
        "message": f"authorization={canary}",
        "location": {"latitude": canary, "longitude": canary},
        "speedMph": canary,
        "headingDegrees": canary,
    }
    # A canary can match a field name or part of the redaction marker.
    # Exercise key and inline redaction without giving away the secret first.
    assert redact(payload) == {
        "safe": [{"vin": REDACTED, "nested": {"refreshToken": REDACTED}}],
        "message": f"authorization={REDACTED}",
        "location": REDACTED,
        "speedMph": REDACTED,
        "headingDegrees": REDACTED,
    }
    text = {"notes": [f"got {canary}; again {canary}."]}
    assert redact(text, secrets=(canary,)) == {"notes": [f"got {REDACTED}; again {REDACTED}."]}


@given(
    limit=st.integers(min_value=1, max_value=20),
    attempts=st.integers(min_value=0, max_value=40),
)
@settings(max_examples=25, deadline=None)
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
