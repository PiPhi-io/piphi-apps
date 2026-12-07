from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

import httpx
import pytest
from piphi_runtime_testkit_python import (
    assert_entities_response,
    build_config_payload,
    build_runtime_headers,
)

from piphi_network_waste_collection import state
from piphi_network_waste_collection.main import app
from piphi_network_waste_collection.persistence import ScheduleStore
from piphi_network_waste_collection.schemas import DeviceConfig


def config(waste_type: str = "Refuse") -> DeviceConfig:
    return DeviceConfig.model_validate({
        "id": "home", "alias": "Home", "schedule_timezone": "UTC",
        "streams": [{"id": "refuse", "waste_type": waste_type, "dates": ["2027-01-01"]}],
    })


@pytest.mark.anyio
async def test_transactional_reconfigure_keeps_old_entry_when_persistence_fails(monkeypatch) -> None:
    state.set_clock(lambda: datetime(2026, 1, 1, tzinfo=UTC))
    await state.apply_config(config())
    original = state.registry.get("home")["config"]
    monkeypatch.setattr(state.schedule_store(), "save", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        await state.apply_config(config("Recycling"))
    assert state.registry.get("home")["config"] == original


@pytest.mark.anyio
async def test_deconfigure_is_idempotent_and_keeps_live_entry_when_delete_fails(monkeypatch) -> None:
    assert await state.remove_config("missing") is False
    await state.apply_config(config())
    store = state.schedule_store()
    original = store.delete

    def failed_delete(_config_id):
        raise OSError("disk full")

    monkeypatch.setattr(store, "delete", failed_delete)
    with pytest.raises(OSError):
        await state.remove_config("home")
    assert state.registry.get("home") is not None
    assert len(store.load_all()) == 1
    monkeypatch.setattr(store, "delete", original)
    assert await state.remove_config("home") is True
    assert await state.remove_config("home") is False


@pytest.mark.anyio
async def test_restart_restore_stable_entity_identity_and_removal(tmp_path) -> None:
    store = ScheduleStore(tmp_path / "persist.sqlite3")
    state.set_store(store)
    await state.apply_config(config())
    first_id = (await _entities())[0]["id"]
    state.registry.remove("home")
    await state.restore_configs()
    assert (await _entities())[0]["id"] == first_id == "home:refuse"
    renamed = config("Mixed recycling")
    await state.apply_config(renamed)
    assert (await _entities())[0]["id"] == first_id
    assert await state.remove_config("home") is True
    state.registry.remove("home")
    await state.restore_configs()
    assert await _entities() == []


async def _entities() -> list[dict]:
    from piphi_network_waste_collection.routes.entities import entities
    return (await entities())["entities"]


def test_v1_database_migrates_without_losing_schedule(tmp_path) -> None:
    path = tmp_path / "v1.sqlite3"
    payload = config().model_dump(mode="json")
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE schedules(config_id TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at TEXT NOT NULL)")
        connection.execute("INSERT INTO schedules VALUES (?, ?, ?)", ("home", json.dumps(payload), "2026-01-01T00:00:00Z"))
        connection.execute("PRAGMA user_version = 1")
    store = ScheduleStore(path)
    store.migrate()
    assert store.load_all() == [payload]
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2


@pytest.mark.anyio
async def test_diagnostics_redact_dates_and_waste_labels() -> None:
    await state.apply_config(config("Sensitive label"))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        body = (await client.get("/diagnostics")).json()
    encoded = json.dumps(body)
    assert "Sensitive label" not in encoded
    assert "2027-01-01" not in encoded


@pytest.mark.anyio
async def test_auth_fails_closed_and_development_bypass_is_scoped(monkeypatch) -> None:
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/entities")).status_code == 503
        monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-secret")
        assert (await client.get("/entities")).status_code == 401
        assert (await client.get("/entities", headers={"X-PiPhi-Integration-Token": "runtime-secret"})).status_code == 200


@pytest.mark.anyio
async def test_runtime_testkit_configuration_and_entities_contract(monkeypatch) -> None:
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    payload = build_config_payload(
        config_id="testkit-home",
        device_id="testkit-home",
        integration_id="piphi-network-waste-collection",
        extra={
            "schedule_timezone": "UTC",
            "streams": [{"id": "recycling", "waste_type": "Recycling", "dates": ["2099-01-01"]}],
        },
    )
    headers = build_runtime_headers(internal_token="test-token")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        configured = await client.post("/config", json=payload, headers=headers)
        assert configured.status_code == 200
        response = await client.get("/entities", headers=headers)
        assert response.status_code == 200
        body = assert_entities_response(response.json())
        assert body["entities"][0]["id"] == "testkit-home:recycling"
