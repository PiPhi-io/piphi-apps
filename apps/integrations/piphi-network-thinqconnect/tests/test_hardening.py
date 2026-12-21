from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

from fastapi.testclient import TestClient
from hypothesis import given, strategies as st
from piphi_runtime_testkit_python import build_runtime_headers

from piphi_network_thinqconnect.app import app
from piphi_network_thinqconnect.contract.config import routes as config_module
from piphi_network_thinqconnect.lib.normalization import stable_account_id, stable_client_id
from piphi_network_thinqconnect.lib.privacy import REDACTED, redact_sensitive
from piphi_network_thinqconnect.lib.store import credential_store, registry, runtime_context

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "sdk-1.0.14"


class DoneTask:
    def done(self) -> bool:
        return True

    def cancel(self) -> None:
        return None


def reset() -> None:
    registry.entries.clear()
    registry.state_snapshots.clear()
    registry.recent_events.clear()
    credential_store.clear()
    runtime_context.auth.container_id = ""
    runtime_context.auth.internal_token = ""
    runtime_context.process_state.background_tasks.clear()


@given(
    st.text(alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd")), min_size=12, max_size=40).map(lambda value: f"PAT-{value}"),
    st.sampled_from(["US", "GB", "KR"]),
)
def test_account_and_client_identity_are_stable_properties(token: str, country: str) -> None:
    assert stable_account_id(access_token=token, country_code=country) == stable_account_id(
        access_token=token, country_code=country.lower()
    )
    assert stable_client_id(access_token=token, country_code=country) == stable_client_id(
        access_token=token, country_code=country.lower()
    )
    assert token not in stable_account_id(access_token=token, country_code=country)


@given(st.recursive(st.none() | st.booleans() | st.integers() | st.text(max_size=40), lambda child: st.lists(child, max_size=4) | st.dictionaries(st.text(min_size=1, max_size=12), child, max_size=4), max_leaves=20))
def test_recursive_redaction_never_retains_secret_fields(value) -> None:
    payload = {"nested": value, "access_token": "PROPERTY-SECRET", "authorization": "Bearer PROPERTY-SECRET"}
    rendered = repr(redact_sensitive(payload, secrets=("PROPERTY-SECRET",)))
    assert "PROPERTY-SECRET" not in rendered
    assert redact_sensitive(payload)["access_token"] == REDACTED


def test_frozen_fixture_has_explicit_non_live_provenance() -> None:
    fixture = json.loads((FIXTURE_ROOT / "simulator-ac.json").read_text())
    provenance = (FIXTURE_ROOT / "PROVENANCE.md").read_text()
    assert fixture["qualification"] == "simulator-only-unverified"
    assert fixture["source"] == "official-thinqconnect-1.0.14-public-property-catalog"
    assert "51a72ebf" in provenance
    assert "must never enable live appliance writes" in provenance


def test_operational_routes_fail_closed_before_runtime_auth() -> None:
    reset()
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        for path in ("/entities", "/accounts", "/events", "/diagnostics", "/ui-config", "/contract", "/openapi.json", "/docs"):
            assert client.get(path).status_code in {401, 503}


def test_explicit_account_selection_and_duplicate_device_rejection(monkeypatch, provider_peer) -> None:
    reset()
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: DoneTask())
    headers = build_runtime_headers(container_id="runtime-456", internal_token="secret-token")
    payload = {
        "id": "cfg-one",
        "device_id": "sim-thinq-ac",
        "device_type": "DEVICE_AIR_CONDITIONER",
        "country_code": "US",
        "account_id": stable_account_id(access_token="peer-token", country_code="US"),
        "access_token": "peer-token",
    }
    with TestClient(app) as client:
        assert client.post("/config", json=payload, headers=headers).status_code == 200
        duplicate = client.post("/config", json={**payload, "id": "cfg-two"}, headers=headers)
        accounts = client.get("/accounts", headers=headers)
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["code"] == "duplicate_account_device"
    assert accounts.json()["accounts"][0]["account_id"] == payload["account_id"]


def test_failed_transactional_reconfigure_preserves_last_good_entry(monkeypatch, provider_peer) -> None:
    reset()
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: DoneTask())
    headers = build_runtime_headers(container_id="runtime-456", internal_token="secret-token")
    original = {
        "id": "cfg-transaction",
        "device_id": "sim-thinq-ac",
        "device_type": "DEVICE_AIR_CONDITIONER",
        "country_code": "US",
        "access_token": "peer-token",
    }
    with TestClient(app) as client:
        assert client.post("/config", json=original, headers=headers).status_code == 200
        before = registry.get("cfg-transaction")
        last_good_state = deepcopy(before["latest_state"])
        registry.state_snapshots.pop("cfg-transaction", None)
        monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("injected start failure")))
        try:
            client.post("/config", json={**original, "poll_interval_seconds": 120}, headers=headers)
        except RuntimeError:
            pass
    assert registry.get("cfg-transaction") is before
    assert registry.get("cfg-transaction")["latest_state"] == last_good_state
    assert "cfg-transaction" not in registry.state_snapshots


def test_quota_failure_marks_last_good_stale_with_controlled_clock(monkeypatch, provider_peer) -> None:
    reset()
    now = 1000.0
    monkeypatch.setattr(config_module, "clock", lambda: now)
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: DoneTask())
    headers = build_runtime_headers(container_id="runtime-456", internal_token="secret-token")
    with TestClient(app) as client:
        assert client.post(
            "/config",
            json={"id": "cfg-quota", "device_id": "sim-thinq-ac", "device_type": "DEVICE_AIR_CONDITIONER", "country_code": "US", "access_token": "peer-token"},
            headers=headers,
        ).status_code == 200
        async def rate_limited(_device):
            from piphi_network_thinqconnect.lib.client import ThinQClientError
            raise ThinQClientError("quota", category="rate_limited", retryable=True)
        monkeypatch.setattr(config_module, "_fetch_normalized_state", rate_limited)
        response = client.get("/state?device_id=sim-thinq-ac&refresh=true", headers=headers)
    assert response.status_code == 429
    entry = registry.get("cfg-quota")
    assert entry["latest_state"]["freshness"]["stale"] is True
    assert entry["latest_state"]["acquisition_status"] == "failed"
    assert entry["retry_not_before"] == 1030.0
