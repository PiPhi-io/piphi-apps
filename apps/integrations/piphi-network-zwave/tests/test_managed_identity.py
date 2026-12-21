import json
import os
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from piphi_network_zwave import state
from piphi_network_zwave.main import app
from piphi_network_zwave.sidecar_client import SidecarError

pytestmark = pytest.mark.anyio
PINS = {"expected_controller_identity_hash": "b" * 64, "expected_network_identity_hash": "a" * 64}


async def test_health_is_liveness_only():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/health")
        assert response.status_code == 200
        assert response.json() == {
            "status": "ok", "integration": {"id": "piphi-network-zwave"}, "runtime": {},
        }


async def test_private_store_does_not_reuse_existing_temp_or_leave_failed_write(monkeypatch):
    path = state.CONFIG_STORE_PATH
    sentinel = path.with_suffix(".tmp")
    sentinel.write_bytes(b"unrelated")
    await state._persist_config_replacement("first", {"id": "first"})
    assert sentinel.read_bytes() == b"unrelated"
    original = path.read_bytes()

    def fail_replace(source, target):
        assert source.parent == target.parent
        if os.name == "posix":
            assert source.stat().st_mode & 0o077 == 0
        raise OSError("replace failed")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        await state._persist_config_removal("first")
    assert path.read_bytes() == original
    assert set(path.parent.iterdir()) == {path, sentinel}


@pytest.mark.parametrize("pins", [
    {}, {"expected_controller_identity_hash": "b" * 64}, {"expected_network_identity_hash": "a" * 64},
    {**PINS, "expected_controller_identity_hash": None}, {**PINS, "expected_network_identity_hash": " "},
    {**PINS, "expected_network_identity_hash": "bad"}, {**PINS, "expected_network_identity_hash": "b" * 64},
])
@pytest.mark.parametrize("mixed", [False, True])
async def test_unpinned_store_skipped_before_any_probe(monkeypatch, pins, mixed):
    records = [{"id": "legacy", "container_id": "owner-container", **pins}]
    if mixed:
        records.insert(0, {"id": "pinned", "container_id": "owner-container", **PINS})
    original = json.dumps(records, indent=2).encode() + b"\n"
    state.CONFIG_STORE_PATH.write_bytes(original)
    monkeypatch.setattr(state, "client_factory", lambda: pytest.fail("unexpected sidecar probe"))
    await state.restore_persisted_configs()
    assert state.CONFIG_STORE_PATH.read_bytes() == original
    assert all(state.registry.get(row["id"]) is None and row["id"] not in state.supervisors for row in records)


async def test_mixed_radio_pins_rejected_before_restore(monkeypatch):
    records = [{"id": "first", "container_id": "owner-container", **PINS},
               {"id": "second", "container_id": "owner-container", **PINS, "expected_network_identity_hash": "c" * 64}]
    original = json.dumps(records).encode()
    state.CONFIG_STORE_PATH.write_bytes(original)
    monkeypatch.setattr(state, "client_factory", lambda: pytest.fail("unexpected sidecar probe"))
    await state.restore_persisted_configs()
    assert state.CONFIG_STORE_PATH.read_bytes() == original


async def test_failed_restore_preserves_entire_controller_store(fake_sidecar, monkeypatch):
    class SecondControllerFails(fake_sidecar):
        async def snapshot(self):
            if type(self).snapshot_calls:
                raise SidecarError("offline")
            return await super().snapshot()

    monkeypatch.setattr(state, "client_factory", SecondControllerFails)
    records = [{"id": name, "container_id": "owner-container", **PINS} for name in ("first", "second", "third")]
    original = json.dumps(records, indent=2).encode()
    state.CONFIG_STORE_PATH.write_bytes(original)
    try:
        with pytest.raises(ValueError, match="controller_configuration_unavailable"):
            await state.restore_persisted_configs()
        assert state.CONFIG_STORE_PATH.read_bytes() == original
        assert "first" not in state.supervisors
        assert state.registry.get("first") is None
        monkeypatch.setattr(state, "client_factory", fake_sidecar)
        await state.restore_persisted_configs()
        assert all(state.registry.get(record["id"]) for record in records)
        assert state.CONFIG_STORE_PATH.read_bytes() == original
    finally:
        for record in records:
            await state.remove_config(record["id"])


@pytest.mark.parametrize("missing", ["both", "PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_no_first_caller_or_unprovisioned_restore(core_headers, monkeypatch, missing):
    for key in ("PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"):
        if missing in ("both", key):
            monkeypatch.delenv(key)
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED_TESTS", "true")
    auth = state.runtime.auth
    monkeypatch.setattr(auth, "container_id", "")
    monkeypatch.setattr(auth, "internal_token", "")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/contract")).status_code == 503
        for path in ("/config", "/config/sync", "/discover", "/command", "/deconfigure"):
            response = await client.post(path, headers=core_headers, json={"id": "test", "container_id": "owner-container"})
            assert response.status_code == 503, path
        assert not auth.container_id and not auth.internal_token
    apply = AsyncMock()
    monkeypatch.setattr(state, "apply_config", apply)
    state.CONFIG_STORE_PATH.write_text(json.dumps([{"id": "test", "container_id": "owner-container", **PINS}]))
    await state.restore_persisted_configs()
    apply.assert_not_called()


async def test_exact_scope_before_dispatch(core_headers, fake_sidecar, monkeypatch):
    monkeypatch.setattr(state.runtime.auth, "container_id", "stale")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "stale")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/contract", headers=dict.fromkeys(core_headers, "stale"))).status_code == 401
        for key, value in core_headers.items():
            assert (await client.get("/contract", headers=[*core_headers.items(), (key, value)])).status_code == 401
            assert (await client.get("/contract", headers={**core_headers, key: "wrong"})).status_code == 401
            assert (await client.get("/contract", headers={**core_headers, key: value + ",other"})).status_code == 401
        client.headers.update(core_headers)
        conflict = {"container_id": "owner-container", "containerId": "other"}
        assert (await client.post("/config/sync", json=conflict)).status_code == 401
        for key in ("container_id", "containerId"):
            assert (await client.get("/contract", params=[(key, "owner-container")] * 2)).status_code == 401
            for value in ("other", "", None, 1):
                assert (await client.post("/command", json={"target": [{key: value}]})).status_code == 401
            raw = '{"%s":"other","%s":"owner-container"}' % (key, key)
            assert (await client.post("/deconfigure", content=raw)).status_code == 401
        assert fake_sidecar.snapshot_calls == 0
        assert (await client.post("/config/sync", json={"containerId": "owner-container", "configs": []})).status_code == 200
        assert state.runtime.auth.container_id == state.runtime.auth.internal_token == "stale"


async def test_persist_bound_scope_and_preflight_entire_restore(core_headers, monkeypatch):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=core_headers) as client:
        try:
            assert (await client.post("/config", json={"id": "test"})).status_code == 200
            records = json.loads(state.CONFIG_STORE_PATH.read_text())
            assert records[0]["container_id"] == "owner-container"
            assert all(records[0][name] == value for name, value in PINS.items())
        finally:
            await client.post("/deconfigure/test")
    apply = AsyncMock()
    monkeypatch.setattr(state, "apply_config", apply)
    state.CONFIG_STORE_PATH.write_text('[{"id":"bad","container_id":"other","container_id":"owner-container"}]')
    await state.restore_persisted_configs()
    apply.assert_not_called()
    for extra in ({"id": "unbound"}, {"id": "bad", "container_id": "owner-container", "nested": [{"containerId": "other"}]}):
        state.CONFIG_STORE_PATH.write_text(json.dumps([*records, extra]))
        await state.restore_persisted_configs()
        apply.assert_not_called()
    state.CONFIG_STORE_PATH.write_text(json.dumps(records))
    await state.restore_persisted_configs()
    apply.assert_awaited_once()
