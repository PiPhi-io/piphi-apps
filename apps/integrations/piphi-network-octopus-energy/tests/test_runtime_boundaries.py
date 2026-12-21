import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from piphi_runtime_kit_python.automations import AutomationActionResult, SQLiteAutomationIdempotencyStore

from piphi_network_octopus_energy import state
from piphi_network_octopus_energy.main import app
from piphi_network_octopus_energy.schemas import DeviceConfig
from piphi_network_octopus_energy.tariffs import TariffRates, fetch_rates

CONFIG = {"id": "one", "product_code": "AGILE-FLEX-22-11-25", "tariff_code": "E-1R-AGILE-FLEX-22-11-25-A"}
COMMAND = {"command": "refresh", "config_id": "one", "idempotency_key": "same"}
INSTALLED = "ada2b3b4-1054-4c3f-a980-232335235231"
CORE = {"container_id": "unit", "integration_id": INSTALLED}
ITEM = {**CONFIG, **CORE, "config_id": "one"}


@pytest.fixture
def scoped(monkeypatch, runtime_headers):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "unit")
    monkeypatch.setattr(state.runtime.auth, "container_id", "unit")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "test-only")
    monkeypatch.setattr(state, "_persist", lambda **kwargs: None)
    monkeypatch.setattr(state, "fetch_rates", lambda *a, **kw: pytest.fail("unexpected provider access"))
    state.registry.set("one", state.make_entry(DeviceConfig(**CONFIG)))
    return {**runtime_headers, "X-Container-Id": "unit"}


@pytest.mark.anyio
@pytest.mark.parametrize("route", ["/config/sync", "/config", "/command"])
async def test_core_sync_and_receipt_replay(scoped, monkeypatch, route):
    calls = []

    async def provider(*args, **kwargs):
        calls.append(args)
        return TariffRates(27.0, None, "2026-12-18T20:30:00Z", "2026-12-18T20:00:00Z")

    monkeypatch.setattr(state, "fetch_rates", provider)
    aliases = {"containerId": "unit", "integrationId": INSTALLED, "configId": "one"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=scoped) as client:
        snapshot = {**CORE, "integrationId": INSTALLED, "configs": [{**ITEM, **aliases}]}
        if route != "/command":
            assert (await client.post(route, json=ITEM if route == "/config" else snapshot)).status_code == 200
            entry = state.registry.get("one")
            assert entry["integration_id"] == entry["config"]["integration_id"] == INSTALLED
            assert len(calls) == 1
            return
        command = {**COMMAND, **CORE, "target": aliases}
        assert not (await client.post("/command", json=COMMAND)).json()["replayed"]
        assert (await client.post("/command", json=command)).json()["replayed"]
        for target in [{"integrationId": state.INTEGRATION_ID}, {"integration_id": None},
                       {"configId": "other"}, {"integrationId": INSTALLED.upper()}]:
            assert (await client.post("/command", json={**command, "target": target})).status_code == 403
        assert len(calls) == 1
        monkeypatch.setenv("PIPHI_INTEGRATION_ID", "another-installation")
        assert (await client.post("/command", json=COMMAND)).status_code == 503
        assert (await client.post("/deconfigure/one")).status_code == 503


@pytest.mark.anyio
async def test_change_during_validation_prevents_install(scoped, monkeypatch):
    async def provider(*args, **kwargs):
        monkeypatch.setenv("PIPHI_INTEGRATION_ID", "other")
        return TariffRates(27.0, None, "2026-12-18T20:30:00Z", "2026-12-18T20:00:00Z")

    monkeypatch.setattr(state, "fetch_rates", provider)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=scoped) as client:
        assert (await client.post("/config", json=CONFIG)).status_code == 503
        assert state._state_for("one") == {}


@pytest.mark.anyio
async def test_core_nested_deconfigure_checks_both_envelopes(scoped):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=scoped) as client:
        for body in [{"config_id": "other", "config": ITEM}, {"config": {**ITEM, "integrationId": "other"}},
                     {"config_id": "one", "config": None}, {"config": {**ITEM, "id": "other"}}]:
            assert (await client.post("/deconfigure", json=body)).status_code == 403
            assert state.registry.ids() == ["one"]
        assert (await client.post("/deconfigure", json={"config": ITEM})).json()["removed"]
        assert not state.registry.ids()


@pytest.mark.anyio
async def test_failed_deconfigure_retry_is_durable(runtime_headers, monkeypatch):
    store = state._store()
    if os.name == "nt":
        monkeypatch.setattr(os, "fchmod", lambda *_: None, raising=False)
    monkeypatch.setattr(state, "_store", lambda: store)
    monkeypatch.setattr(state, "fetch_rates", lambda *a, **kw: pytest.fail("unexpected provider access"))
    state.registry.set("one", state.make_entry(DeviceConfig(**ITEM)))
    state.registry.update_state("one", {"current_rate": 27}, device_id="one")
    state._persist()
    original = store.path.read_bytes()
    payload = {"config_id": "one", "config": ITEM}
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=runtime_headers) as client:
        with monkeypatch.context() as fail:
            fail.setattr(os, "replace", Mock(side_effect=OSError("write failed")))
            assert (await client.post("/deconfigure", json=payload)).is_server_error
        assert store.path.read_bytes() == original
        retained = state._state_for("one")
        retry = await client.post("/deconfigure", json=payload)
        assert retry.status_code == 200
        assert retry.json() == {"status": "deconfigured", "config_id": "one", "removed": True,
                                "metadata": {"remaining_configs": []}}
        assert retained == {"current_rate": 27}
        assert not (await client.post("/deconfigure", json=payload)).json()["removed"]
    assert not state.registry.ids()
    if os.name == "nt":
        store.path = Mock(wraps=store.path)
        store.path.stat = Mock(return_value=Mock(st_mode=0o600))
    assert state.restore_persisted_state() == 0


@pytest.mark.anyio
async def test_receipt_isolation_across_runtime_restarts():
    ledger = state.automations.idempotency_store
    assert await ledger.claim("refresh:same")
    await ledger.put("refresh:same", AutomationActionResult.success(current_rate=27))
    probe = """
import asyncio
from piphi_network_octopus_energy.state import automations
receipt = asyncio.run(automations.idempotency_store.get("refresh:same"))
print(receipt.result["current_rate"] if receipt else "absent")
"""
    for installed, expected in [(INSTALLED, "27"), ("50b260a0-e4c7-4cf8-a81d-cfafbc79f0dc", "absent")]:
        env = dict(os.environ, PIPHI_INTEGRATION_ID=installed, PIPHI_AUTOMATION_LEDGER_PATH=str(ledger.path),
                   PYTHONPATH=os.pathsep.join([str(Path(state.__file__).parents[1]), *sys.path]))
        result = subprocess.run([sys.executable, "-B", "-c", probe], env=env, capture_output=True,
                                text=True, check=True, timeout=30)
        assert result.stdout.strip() == expected


@pytest.mark.anyio
async def test_sync_ack_identifies_applied_snapshot(scoped, monkeypatch):
    async def provider(*args, **kwargs):
        return TariffRates(27.0, None, "2026-12-18T20:30:00Z", "2026-12-18T20:00:00Z")

    monkeypatch.setattr(state, "fetch_rates", provider)
    monkeypatch.setattr(state.runtime.process_state, "current_generation", None)
    item = {**ITEM, "id": "replacement", "config_id": "replacement"}
    content = {"configs": [item], "deleted_config_ids": ["one"]}
    digest = hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    snapshot = {**CORE, **content, "generation": 1767123456789, "config_hash": f"sha256:{digest}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=scoped) as client:
        response = await client.post("/config/sync", json=snapshot)
        assert response.status_code == 200
        ack = response.json()
        assert ack["status"] == "synced"
        assert ack["generation"] == ack["metadata"]["current_generation"] == snapshot["generation"]
        assert ack["applied"] == ack["active_config_ids"] == ["replacement"]
        assert ack["removed"] == ["one"]
        assert ack["metadata"]["config_hash"] == snapshot["config_hash"]


@pytest.mark.anyio
async def test_invalid_scopes_and_duplicates_precede_snapshot_mutation(scoped):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=scoped) as client:
        for body in [{"configs": [CONFIG, CONFIG]}, {"configs": [CONFIG, {**CONFIG, "integrationId": None}]},
                     {"integration_id": state.INTEGRATION_ID}, {"configs": [{**CONFIG, "configId": "other"}]}]:
            assert (await client.post("/config/sync", json={"container_id": "unit", **body})).is_error
        duplicate = b'{"container_id":"other","container_id":"unit","configs":[]}'
        assert (await client.post("/config/sync", content=duplicate, headers={"Content-Type": "application/json"})).is_error
        assert state.registry.ids() == ["one"]


@pytest.mark.anyio
async def test_matching_camel_snapshot_and_duplicate_headers(scoped, monkeypatch):
    async def provider(*args, **kwargs):
        return TariffRates(27.0, None, "2026-12-18T20:30:00Z", "2026-12-18T20:00:00Z")

    monkeypatch.setattr(state, "fetch_rates", provider)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=scoped) as client:
        for key, value in [("X-Container-Id", "unit"), ("X-Integration-Id", INSTALLED)]:
            assert (await client.get("/state", headers=[(key, value)] * 2)).status_code == 403
        aliases = {"containerId": "unit", "integrationId": INSTALLED}
        snapshot = {**aliases, "configs": [{**CONFIG, **aliases}]}
        assert (await client.post("/config/sync", json=snapshot)).status_code == 200
        for key, value in [("PIPHI_CONTAINER_ID", "unit "), ("PIPHI_INTEGRATION_ID", INSTALLED + " "),
                           ("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-only ")]:
            with monkeypatch.context() as change:
                change.setenv(key, value)
                assert (await client.get("/state")).status_code == 503


@pytest.mark.anyio
async def test_legacy_receipt_is_preserved_but_not_replayed(scoped, monkeypatch):
    ledger = state.automations.idempotency_store
    old = SQLiteAutomationIdempotencyStore(ledger.path)
    old_keys = ["refresh:same", json.dumps(["octopus-v2", "unit", "refresh:same"])]
    for key in old_keys:
        await old.put(key, AutomationActionResult.success(current_rate=12.5))
    calls = []

    async def provider(*args, **kwargs):
        calls.append(args)
        return TariffRates(27.0, None, "2026-12-18T20:30:00Z", "2026-12-18T20:00:00Z")

    monkeypatch.setattr(state, "fetch_rates", provider)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=scoped) as client:
        first = (await client.post("/command", json=COMMAND)).json()
        assert first["current_rate"] == 27 and not first["replayed"]
        second = (await client.post("/command", json=COMMAND)).json()
        assert second["current_rate"] == 27 and second["replayed"]
    assert len(calls) == 1
    for key in old_keys:
        assert (await old.get(key)).result == {"current_rate": 12.5}


@pytest.mark.anyio
async def test_selector_after_claim_finalizes_only_original_receipt(scoped, monkeypatch):
    ledger = state.automations.idempotency_store

    async def interrupted(*args, **kwargs):
        monkeypatch.setenv("PIPHI_OCTOPUS_FAKE_API", "late")
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "other")
        return TariffRates(27.0, None, "2026-12-18T20:30:00Z", "2026-12-18T20:00:00Z")

    monkeypatch.setattr(state, "fetch_rates", interrupted)
    result = await state.automations.dispatch(COMMAND)
    assert not result.ok and "PIPHI_OCTOPUS_FAKE_API" in result.error
    assert state._state_for("one") == {}
    with pytest.raises(RuntimeError):
        await ledger.put("refresh:new", result)
    monkeypatch.delenv("PIPHI_OCTOPUS_FAKE_API")
    assert await ledger.get("refresh:same") is None
    assert await ledger.get("refresh:new") is None
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "unit")
    assert await ledger.get("refresh:same") == result


@pytest.mark.anyio
async def test_selector_allows_release_of_existing_claim_only(scoped, monkeypatch):
    ledger = state.automations.idempotency_store
    assert await ledger.claim("refresh:one")
    monkeypatch.setenv("PIPHI_OCTOPUS_FAKE_API", "late")
    await ledger.release("refresh:one")
    with pytest.raises(RuntimeError):
        await ledger.release("refresh:other")
    monkeypatch.delenv("PIPHI_OCTOPUS_FAKE_API")
    assert await ledger.get("refresh:one") is None


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["retry", "page"])
async def test_selector_blocks_next_http_attempt(monkeypatch, mode):
    requests = []

    def respond(request):
        requests.append(request)
        if mode == "retry":
            return httpx.Response(429)
        monkeypatch.setenv("PIPHI_OCTOPUS_FAKE_API", "late")
        return httpx.Response(200, json={"results": [], "next": str(request.url.copy_add_param("page", "2"))})

    async def backoff(_delay):
        monkeypatch.setenv("PIPHI_OCTOPUS_FAKE_API", "late")

    with pytest.raises(RuntimeError, match="PIPHI_OCTOPUS_FAKE_API"):
        await fetch_rates(CONFIG["product_code"], CONFIG["tariff_code"],
                          transport=httpx.MockTransport(respond), sleep=backoff)
    assert len(requests) == 1


@pytest.mark.anyio
async def test_scope_is_provisioned_and_checked_before_sync(scoped, monkeypatch):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=scoped) as client:
        for route, body in [
            ("/config", {**CONFIG, "containerId": "other"}),
            ("/config", {**CONFIG, "container_id": "unit", "containerId": "other"}),
            ("/config/sync", {"container_id": "other", "configs": []}),
            ("/config/sync", {"container_id": "unit", "configs": [{**CONFIG, "id": "two", "container_id": "other"}]}),
            ("/command", {**COMMAND, "target": {"container_id": "other"}}),
            ("/deconfigure", {"config_id": "one", "container_id": "other"}),
        ]:
            assert (await client.post(route, json=body)).status_code == 403
        assert (await client.post("/telemetry/example", headers={"X-Container-Id": "other"})).status_code == 403
        del client.headers["X-Container-Id"]
        assert (await client.get("/state")).status_code == 403
        monkeypatch.delenv("PIPHI_CONTAINER_ID")
        assert (await client.post("/config/sync", headers=scoped, json={"container_id": "unit"})).status_code == 503
    assert state.registry.ids() == ["one"]
    assert state.runtime.auth.container_id == "unit"


@pytest.mark.anyio
async def test_valid_sync_uses_environment_without_request_enrollment(scoped, monkeypatch):
    monkeypatch.setattr(state.runtime.auth, "container_id", "")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "")

    async def provider(*args, **kwargs):
        return TariffRates(27.0, None, "2026-12-18T20:30:00Z", "2026-12-18T20:00:00Z")

    monkeypatch.setattr(state, "fetch_rates", provider)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=scoped) as client:
        assert (await client.post("/config", json=CONFIG)).status_code == 200
        snapshot = {"container_id": "unit", "configs": [{**CONFIG, "containerId": "unit"}]}
        assert (await client.post("/config/sync", json=snapshot)).status_code == 200
    assert state.registry.get("one")["container_id"] == "unit"
    assert state.runtime.auth.container_id == state.runtime.auth.internal_token == ""


@pytest.mark.anyio
async def test_late_selector_blocks_routes_and_direct_mutations(scoped, monkeypatch):
    monkeypatch.setenv("PIPHI_OCTOPUS_FAKE_API", "release-qualification-v1")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=scoped) as client:
        for route, body in [
            ("/deconfigure/one", {}), ("/deconfigure", {"config_id": "one"}),
            ("/config/sync", {"container_id": "unit", "configs": []}),
            ("/config", CONFIG), ("/events/example", {}), ("/command", COMMAND),
        ]:
            assert (await client.post(route, json=body)).status_code == 503
    with pytest.raises(RuntimeError, match="PIPHI_OCTOPUS_FAKE_API"):
        await state.remove_config("one")
    with pytest.raises(RuntimeError, match="PIPHI_OCTOPUS_FAKE_API"):
        await state.automations.dispatch(COMMAND)
    with pytest.raises(RuntimeError, match="PIPHI_OCTOPUS_FAKE_API"):
        await state.automations.idempotency_store.claim("refresh:same")
    assert state.registry.ids() == ["one"]
