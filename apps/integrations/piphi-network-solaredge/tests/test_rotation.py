import datetime as dt

import httpx
import pytest

from solar_edge import state
from solar_edge.clock import FrozenClock
from solar_edge.persistence import ConfigStore
from solar_edge.schemas import DeviceConfig
from solar_edge.solaredge_client import (
    SolarEdgeAuthenticationError,
    SolarEdgeV2Client,
)

NOW = dt.datetime(2026, 11, 28, 12, tzinfo=dt.timezone.utc)
pytestmark = pytest.mark.anyio


def config(grant="first", site=1, expired=True):
    return DeviceConfig(
        id=f"site-{site}", config_id=f"site-{site}", container_id="runtime", site_id=site,
        access_token="access-" + grant, refresh_token=grant,
        token_expires_at=NOW + dt.timedelta(hours=-1 if expired else 1),
    )


@pytest.fixture
async def provider(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "runtime")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "fixture")
    monkeypatch.setattr(state, "config_store", ConfigStore(tmp_path / "private" / "configs.json"))
    monkeypatch.setattr("solar_edge.service.schedule_telemetry_delivery", lambda **kwargs: None)
    service = state.solaredge_service
    monkeypatch.setattr(service.clock, "now", lambda: NOW)
    monkeypatch.setattr(service, "poll_status", {})
    scenario = {"tokens": [], "power": [], "failure": "", "clock": FrozenClock(NOW)}

    def handler(request):
        path = request.url.path
        if path.endswith("/token"):
            scenario["tokens"].append(request.content)
            if scenario["failure"] == "timeout":
                raise httpx.ReadTimeout("fixture")
            if scenario["failure"] == "malformed":
                return httpx.Response(200, json={"access_token": "incomplete"})
            if scenario["failure"] == "duplicate":
                return httpx.Response(200, content=(
                    b'{"access_token":"new","refresh_token":"a","refresh_token":"b","expires_in":7200}'
                ))
            if scenario["failure"] == "reuse":
                return httpx.Response(200, json={"access_token": "new", "refresh_token": "first", "expires_in": 7200})
            return httpx.Response(200, json={
                "access_token": "access-new", "refresh_token": "rotated", "expires_in": 7200,
            })
        if path.endswith("/power"):
            scenario["power"].append(path)
            if scenario["failure"] == "power":
                return httpx.Response(503)
            return httpx.Response(200, json={"timestamp": scenario["clock"].now().isoformat(), "values": {"pv": 0}})
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        monkeypatch.setattr(state, "SolarEdgeV2Client", lambda **kwargs: SolarEdgeV2Client(
            http_client=http, client_id="fixture", client_secret="fixture", clock=scenario["clock"], **kwargs,
        ))
        monkeypatch.setattr(service, "client_factory", state._client_factory)
        try:
            yield scenario
        finally:
            await service.close()
            for key in list(state.registry.ids()):
                state.registry.remove(key)


async def test_initial_rotation_durable_and_stale_config_cannot_replay(provider):
    await state.apply_config(config())
    session = state.solaredge_service._active["site-1"]
    assert session.config.secret_refresh_token() == "rotated"
    assert state.config_store.load(container="runtime")[0]["refresh_token"] == "rotated"
    with pytest.raises(SolarEdgeAuthenticationError):
        await state.apply_config(config())
    assert session.config.secret_refresh_token() == "rotated"
    assert len(provider["tokens"]) == 1


async def test_restore_commits_rotation_before_power_even_on_failure_and_keeps_siblings(provider):
    state.config_store.save([state._serialize_config(config()), state._serialize_config(config("second", 2, False))], container="runtime")
    provider["failure"] = "power"
    assert await state.restore_persisted_configs() == 0
    rows = state.config_store.load(container="runtime")
    assert [row["refresh_token"] for row in rows] == ["rotated", "second"]
    provider["failure"] = ""
    assert await state.restore_persisted_configs() == 2
    assert len(provider["tokens"]) == 1


async def test_failed_candidate_never_writes_into_working_grant(provider):
    await state.apply_config(config("working", expired=False))
    provider["failure"] = "power"
    with pytest.raises(SolarEdgeAuthenticationError, match="reauthorize"):
        await state.apply_config(config("candidate"))
    assert state.solaredge_service._active["site-1"].config.secret_refresh_token() == "working"
    assert state.config_store.load(container="runtime")[0]["refresh_token"] == "working"
    with pytest.raises(SolarEdgeAuthenticationError):
        await state.apply_config(config("candidate"))
    assert len(provider["tokens"]) == 1


async def test_failed_initial_read_requires_reauthorization_across_restart(provider):
    from solar_edge.main import app

    provider["failure"] = "power"
    headers = {"X-Container-Id": "runtime", "X-PiPhi-Integration-Token": "fixture"}
    body = state._serialize_config(config())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers) as api:
        for _ in range(2):
            response = await api.post("/config", json=body)
            assert response.status_code == 409
            assert response.json()["detail"]["reauth_required"] is True
            assert not state.solaredge_service.active_config_ids
            state.config_store = ConfigStore(state.config_store.path)
            assert await state.restore_persisted_configs() == 0
    assert len(provider["tokens"]) == 1


@pytest.mark.parametrize("existing,rotate", [(False, True), (True, True), (True, False)])
async def test_final_save_failure_does_not_activate_or_replay_candidate(provider, monkeypatch, existing, rotate):
    from solar_edge.main import app

    service = state.solaredge_service
    if existing:
        await state.apply_config(config("working", expired=False))
    original = service._active.get("site-1")
    poller = service._poll_tasks.get("site-1")
    snapshot = state.registry.state_snapshots.get("site-1")
    entry = state.registry.get("site-1")
    deliveries = []
    monkeypatch.setattr("solar_edge.service.schedule_telemetry_delivery", lambda **kw: deliveries.append(kw))
    saves = []

    def fail_final_save(records, *, container):
        saves.append(len(provider["power"]))
        raise OSError("synthetic write failure")

    monkeypatch.setattr(state.config_store, "save", fail_final_save)
    headers = {"X-Container-Id": "runtime", "X-PiPhi-Integration-Token": "fixture"}
    body = state._serialize_config(config("candidate", expired=rotate))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers) as api:
        response = await api.post("/config", json=body)
        assert saves == [int(existing) + 1]
        if rotate:
            assert response.status_code == 409
            assert response.json()["detail"]["reauth_required"] is True
            state.config_store = ConfigStore(state.config_store.path)
            assert (await api.post("/config", json=body)).status_code == 409
        else:
            assert response.status_code == 500
            assert response.json()["detail"] == {"error": "config_persistence_failed"}
    assert service._active.get("site-1") is original
    assert service._poll_tasks.get("site-1") is poller
    assert state.registry.get("site-1") is entry
    assert state.registry.state_snapshots.get("site-1") is snapshot
    rows = state.config_store.load(container="runtime")
    assert [row["refresh_token"] for row in rows] == (["working"] if existing else [])
    assert len(provider["tokens"]) == int(rotate)
    assert len(provider["power"]) == int(existing) + 1
    assert not deliveries


async def test_cached_power_expires_on_reads_without_polling(provider, monkeypatch):
    from solar_edge.main import app

    clock = provider["clock"]
    monkeypatch.setattr(state.solaredge_service.clock, "now", clock.now)
    await state.apply_config(config(expired=False))
    headers = {"X-Container-Id": "runtime", "X-PiPhi-Integration-Token": "fixture"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers) as api:
        async def cached():
            return (await api.get("/state")).json()["entries"]["site-1"]

        original = await cached()
        clock.advance(seconds=1200)
        assert (await cached())["latest_state"]["stale"] is False
        clock.advance(seconds=1)
        assert state.solaredge_service.freshness_summary()["stale_config_count"] == 1
        aged = await cached()
        latest = aged["latest_state"]
        assert latest["stale"] and not latest["available"] and not latest["read_failed"]
        assert latest["production_power_w"] == 0
        assert latest["source_observed_at"] == NOW.isoformat()
        assert aged["last_updated"] == original["last_updated"]
        assert state.solaredge_service.freshness_summary()["read_failure_count"] == 0
        assert len(provider["power"]) == 1
        await state.solaredge_service.refresh("site-1")
        assert not (await cached())["latest_state"]["stale"]
        assert state.solaredge_service.freshness_summary()["stale_config_count"] == 0


@pytest.mark.parametrize("failure", ["timeout", "malformed", "duplicate", "reuse"])
async def test_uncertain_rotation_is_not_replayed_after_restart(provider, failure):
    state.config_store.save([state._serialize_config(config())], container="runtime")
    provider["failure"] = failure
    assert await state.restore_persisted_configs() == 0
    state.config_store = ConfigStore(state.config_store.path)
    assert await state.restore_persisted_configs() == 0
    assert len(provider["tokens"]) == 1


async def test_active_refresh_updates_exact_session_and_rejects_stale_sync(provider, monkeypatch):
    monkeypatch.setattr(state.solaredge_service.clock, "now", provider["clock"].now)
    original = config(expired=False)
    await state.apply_config(original)
    provider["clock"].advance(hours=1)
    await state.solaredge_service.refresh("site-1")
    active = state.solaredge_service._active["site-1"]
    assert active.config.secret_refresh_token() == "rotated"
    assert state.config_store.load(container="runtime")[0]["refresh_token"] == "rotated"
    with pytest.raises(SolarEdgeAuthenticationError):
        await state.apply_config(original)
    assert len(provider["tokens"]) == 1


async def test_ambiguous_saved_owners_rejected_before_exchange(provider):
    rows = [state._serialize_config(config()), state._serialize_config(config("different"))]
    state.config_store.save(rows, container="runtime")
    assert await state.restore_persisted_configs() == 0
    assert not provider["tokens"]


async def test_reservation_failure_never_sends_refresh(provider, monkeypatch):
    def unavailable(_):
        raise OSError("offline")

    monkeypatch.setattr(state.config_store, "_write", unavailable)
    with pytest.raises(OSError):
        await state.apply_config(config())
    assert not provider["tokens"]


async def test_failed_restore_sibling_survives_another_config_update(provider):
    state.config_store.save([state._serialize_config(config())], container="runtime")
    provider["failure"] = "power"
    assert await state.restore_persisted_configs() == 0
    provider["failure"] = ""
    await state.apply_config(config("different", 2, False))
    rows = state.config_store.load(container="runtime")
    assert {row["site_id"]: row["refresh_token"] for row in rows} == {1: "rotated", 2: "different"}
    assert await state.remove_config("site-1")
    assert [row["site_id"] for row in state.config_store.load(container="runtime")] == [2]


async def test_replaced_grant_cannot_be_restored_by_stale_sync(provider):
    old = config(expired=False)
    await state.apply_config(old)
    await state.apply_config(config("renewed", expired=False))
    with pytest.raises(SolarEdgeAuthenticationError):
        await state.apply_config(old)
    assert state.config_store.load(container="runtime")[0]["refresh_token"] == "renewed"
