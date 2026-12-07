from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from piphi_network_aqara import runtime
from piphi_network_aqara.app import set_oauth_transport
from piphi_network_aqara.fake_api import FakeAqaraTransport
from piphi_network_aqara.oauth import AqaraOAuthFlowStore, AqaraOAuthSettings
from piphi_network_aqara.persistence import AqaraConfigStore

ROOT = Path(__file__).parents[1]


def test_bronze_quality_mapping_is_complete_evidence_backed_and_not_certification() -> None:
    quality = json.loads((ROOT / "quality-scale.yaml").read_text())
    manifest = json.loads((ROOT / "src/manifest.json").read_text())
    assert quality["target_tier"] == manifest["marketplace"]["quality_tier"] == "bronze"
    assert quality["certification_claim"] is False
    assert len(quality["rules"]) == 20
    for name, rule in quality["rules"].items():
        assert rule["status"] in {"done", "exempt"}, name
        if rule["status"] == "done":
            assert rule.get("evidence"), name
            assert all((ROOT / item.split("#", 1)[0]).exists() for item in rule["evidence"])
        else:
            assert rule.get("comment")


def test_release_governance_and_read_only_contract_are_exact() -> None:
    manifest = json.loads((ROOT / "src/manifest.json").read_text())
    assert manifest["marketplace"]["governance"] == {
        "schema_version": 1,
        "publication_status": "stable",
        "rollout_percent": 100,
        "lifecycle_status": "active",
        "qualification": {"status": "unverified"},
    }
    assert manifest["marketplace"]["quality_tier"] == "bronze"
    assert set(manifest["commands"]) == {"refresh"}
    container = manifest["runtime"]["linux"]["container"]
    assert container["read_only"] is True
    assert container["privileged"] is False
    assert container["cap_drop"] == ["ALL"]


@pytest.mark.asyncio
async def test_routes_fail_closed_except_health_callback_and_provider_push(async_client: httpx.AsyncClient) -> None:
    unauthenticated = httpx.AsyncClient(transport=async_client._transport, base_url="http://testserver")
    try:
        assert (await unauthenticated.get("/health")).status_code == 200
        for path in ("/state", "/entities", "/events", "/diagnostics", "/ui-config", "/docs", "/openapi.json"):
            assert (await unauthenticated.get(path)).status_code == 401, path
        assert (await unauthenticated.post("/config", json={})).status_code == 401
        assert (await unauthenticated.post("/command", json={})).status_code == 401
        assert (await unauthenticated.post("/push/aqara", json={})).status_code == 401
    finally:
        await unauthenticated.aclose()


@pytest.mark.asyncio
async def test_oauth_state_callback_session_and_replay_are_bounded(
    async_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PIPHI_AQARA_APP_ID", "fixture-client")
    monkeypatch.setenv("PIPHI_AQARA_APP_KEY", "fixture-secret")
    monkeypatch.setenv("PIPHI_AQARA_KEY_ID", "fixture-key-id")
    monkeypatch.setenv("PIPHI_AQARA_REDIRECT_URI", "https://fixture.invalid/oauth/callback")
    transport = FakeAqaraTransport()
    set_oauth_transport(transport)
    started = (await async_client.post("/oauth/start", json={"region": "eu"})).json()
    query = parse_qs(urlparse(started["authorization_url"]).query)
    assert query["state"] == [started["state"]]
    first = await async_client.get("/oauth/callback", params={"state": started["state"], "code": "fixture-code"})
    assert first.status_code == 200
    replay = await async_client.get("/oauth/callback", params={"state": started["state"], "code": "fixture-code"})
    assert replay.status_code == 400
    set_oauth_transport(None)


def test_oauth_flow_store_evicts_and_expires_deterministically() -> None:
    now = [100.0]
    store = AqaraOAuthFlowStore(clock=lambda: now[0], ttl_seconds=10, max_flows=2)
    settings = AqaraOAuthSettings("id", "secret", "key", "https://example.invalid/callback")
    first = store.start(settings, region="us")["state"]
    store.start(settings, region="us")
    store.start(settings, region="us")
    with pytest.raises(Exception, match="invalid_or_expired_state"):
        store.consume_state(first)
    state = store.start(settings, region="us")["state"]
    now[0] += 11
    with pytest.raises(Exception, match="invalid_or_expired_state"):
        store.consume_state(state)


def test_private_atomic_persistence_refuses_world_readable_file(tmp_path: Path) -> None:
    path = tmp_path / "private" / "configs.json"
    store = AqaraConfigStore(path)
    store.save({"one": {"access_token": "canary"}})
    if os.name == "nt":
        from piphi_network_aqara import windows_private

        with windows_private._identity() as (sid, text):
            with windows_private._handle(path) as handle:
                windows_private._verify(handle, sid, text, False)
    else:
        assert path.stat().st_mode & 0o077 == 0
    assert store.load()["one"]["access_token"] == "canary"
    if os.name == "nt":
        subprocess.run(
            ["icacls", str(path), "/grant", "*S-1-1-0:(R)"],
            check=True, capture_output=True,
        )
    else:
        path.chmod(0o644)
    with pytest.raises(PermissionError):
        store.load()


def test_stable_identity_is_namespaced_deterministic_and_account_scoped() -> None:
    identity = runtime.stable_entity_id(region="us", open_id="account-a", did="device-1")
    assert identity.startswith("aqara-device-")
    assert identity == runtime.stable_entity_id(region="US", open_id="account-a", did="device-1")
    assert identity != runtime.stable_entity_id(region="us", open_id="account-b", did="device-1")


@pytest.mark.asyncio
async def test_all_consequential_commands_fail_closed(async_client: httpx.AsyncClient, fake_cloud_client) -> None:
    fake_cloud_client.devices["device-1"] = runtime.AqaraCloudDevice("device-1", "Sensor", "lumi.sensor_ht.test")
    response = await async_client.post(
        "/config",
        json={
            "id": "config-1", "region": "us", "app_id": "app", "key_id": "key", "app_key": "secret",
            "access_token": "access", "refresh_token": "refresh", "open_id": "account", "did": "device-1",
        },
    )
    assert response.status_code == 200
    entity = (await async_client.get("/entities")).json()["entities"][0]
    assert [item["id"] for item in entity["available_commands"]] == ["refresh"]
    for command in ("turn_on", "set_temperature", "open", "run_scene"):
        denied = await async_client.post(
            "/command",
            headers={"X-PiPhi-Idempotency-Key": f"deny-{command}"},
            json={"command": command, "config_id": "config-1", "args": {}},
        )
        assert denied.status_code == 400
    assert fake_cloud_client.writes == []
    assert fake_cloud_client.trait_writes == []
    assert fake_cloud_client.scene_runs == []


def test_simulator_and_live_qualification_boundary_is_explicit() -> None:
    provenance = json.loads((ROOT / "tests/fixtures/provenance.json").read_text())
    assert provenance["fixtures_are_synthetic"] is True
    assert provenance["live_account_or_device"] is False
    assert provenance["qualification_status"] == "unverified"
    assert {item["owner"] for item in provenance["sources"]} == {"Aqara", "Home Assistant"}
