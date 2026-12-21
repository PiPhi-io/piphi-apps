from __future__ import annotations

import datetime as dt
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from solar_edge.clock import FrozenClock
from solar_edge.main import app
from solar_edge.persistence import ConfigStore
from solar_edge.schemas import DeviceConfig
from solar_edge.service import SolarEdgeRuntimeService
from solar_edge.solaredge_client import SolarEdgeContractError, SolarEdgeReading, SolarEdgeV2Client

NOW = dt.datetime(2026, 11, 28, 12, tzinfo=dt.timezone.utc)


class Registry:
    def __init__(self):
        self.state_snapshots = {}

    def update_state(self, config_id, state, *, device_id):
        self.state_snapshots[config_id] = {"state": dict(state), "device_id": device_id}


class GoodClient:
    def __init__(self):
        self.site_id = 0
        self.closed = False

    async def authenticate(self, config):
        self.site_id = config.site_id

    async def read(self, *, include_summary):
        return SolarEdgeReading(
            self.site_id, f"Site {self.site_id}", "Active", "2026-11-28T12:00:00+00:00", "W",
            1000.0, 500.0, -500.0, None, None, today_energy_kwh=5.0,
        )

    async def close(self):
        self.closed = True


class BadClient(GoodClient):
    async def authenticate(self, config):
        raise RuntimeError("injected replacement failure")


def config(config_id: str, site_id: int, *, refresh: str = "refresh") -> DeviceConfig:
    return DeviceConfig(
        id=config_id, site_id=site_id, access_token="access", refresh_token=refresh,
        token_expires_at=NOW + dt.timedelta(hours=1), poll_interval_seconds=3600,
    )


@pytest.mark.anyio
async def test_all_operational_routes_fail_closed_without_runtime_auth() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for method, path in (
            ("GET", "/diagnostics"), ("POST", "/discover"), ("GET", "/entities"),
            ("GET", "/state"), ("GET", "/events"), ("POST", "/config"),
            ("POST", "/config/sync"), ("POST", "/command"), ("POST", "/oauth/start"),
            ("POST", "/oauth/revoke/missing"), ("GET", "/ui-config"),
        ):
            response = await client.request(method, path, json={})
            assert response.status_code == 401, path
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/oauth/callback")).status_code == 422


def test_persistence_is_atomic_owner_only_and_round_trips_rotated_tokens(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "private" / "configs.json")
    payload = [{"id": "cfg", "container_id": "site", "site_id": 7, "access_token": "access-canary", "refresh_token": "refresh-canary"}]
    store.save(payload, container="site")
    assert store.path.stat().st_mode & 0o777 == 0o600
    assert store.path.parent.stat().st_mode & 0o777 == 0o700
    assert store.load(container="site") == payload
    assert not store.path.with_suffix(".json.tmp").exists()


@pytest.mark.anyio
async def test_failed_reauth_or_reconfigure_keeps_last_working_session(monkeypatch) -> None:
    monkeypatch.setattr("solar_edge.service.schedule_telemetry_delivery", lambda **_kwargs: None)
    clients = iter([GoodClient(), BadClient()])
    service = SolarEdgeRuntimeService(
        registry=Registry(), runtime=SimpleNamespace(process_state=object(), auth=object()),
        telemetry=object(), client_factory=lambda: next(clients), clock=FrozenClock(NOW),
    )
    entry = {"config_id": "cfg", "device_id": "solaredge-site-1"}
    await service.configure(config("cfg", 1), entry)
    original = service._active["cfg"]
    with pytest.raises(RuntimeError, match="injected"):
        await service.configure(config("cfg", 1, refresh="replacement"), entry)
    assert service._active["cfg"] is original
    assert original.client.closed is False
    await service.close()


@pytest.mark.anyio
async def test_multi_site_sessions_have_bounded_tasks_and_unload_independently(monkeypatch) -> None:
    monkeypatch.setattr("solar_edge.service.schedule_telemetry_delivery", lambda **_kwargs: None)
    service = SolarEdgeRuntimeService(
        registry=Registry(), runtime=SimpleNamespace(process_state=object(), auth=object()),
        telemetry=object(), client_factory=GoodClient, clock=FrozenClock(NOW),
    )
    for number in (1, 2):
        await service.configure(
            config(f"cfg-{number}", number),
            {"config_id": f"cfg-{number}", "device_id": f"solaredge-site-{number}"},
        )
    assert service.active_config_ids == ["cfg-1", "cfg-2"]
    assert len(service._poll_tasks) == len(service.active_config_ids) == 2
    first_client = service._active["cfg-1"].client
    assert await service.remove("cfg-1") is True
    assert first_client.closed is True
    assert service.active_config_ids == ["cfg-2"]
    assert len(service._poll_tasks) == 1
    await service.close()


@pytest.mark.anyio
@pytest.mark.parametrize("invalid", [
    {"last_update": "2026-11-28T11:39:59Z"},
    {"last_update": None},
    {"production_power_w": None, "consumption_power_w": None, "grid_power_w": None},
    {"production_power_w": float("nan")},
])
async def test_invalid_sample_preserves_last_good_and_cannot_replace_session(monkeypatch, invalid):
    deliveries = []
    monkeypatch.setattr("solar_edge.service.schedule_telemetry_delivery", lambda **kw: deliveries.append(kw))

    class Sequence(GoodClient):
        bad = False

        async def read(self, *, include_summary):
            reading = await super().read(include_summary=include_summary)
            if self.bad:
                return replace(reading, **invalid)
            return replace(reading, last_update="2026-11-28T11:45:00Z")

    client, candidate = Sequence(), Sequence()
    clients = iter([client, candidate])
    registry = Registry()
    service = SolarEdgeRuntimeService(
        registry=registry, runtime=SimpleNamespace(process_state=object(), auth=object()),
        telemetry=object(), client_factory=lambda: next(clients), clock=FrozenClock(NOW),
    )
    entry = {"config_id": "cfg", "device_id": "site"}
    try:
        await service.configure(config("cfg", 1), entry)
        client.bad = candidate.bad = True
        with pytest.raises(SolarEdgeContractError):
            await service.refresh("cfg")
        state = registry.state_snapshots["cfg"]["state"]
        assert state["stale"] and not state["available"] and state["read_failed"]
        assert state["production_power_w"] == 1000 and state["source_observed_at"] == "2026-11-28T11:45:00+00:00"
        assert deliveries[0]["timestamp"] == state["source_observed_at"]
        assert deliveries[-1]["metrics"] == {"connected": False, "read_failed": True}
        assert service.freshness_summary()["stale_config_count"] == 1
        with pytest.raises(SolarEdgeContractError):
            await service.configure(config("cfg", 1, refresh="replacement"), entry)
        assert candidate.closed and not client.closed
        client.bad = False
        assert not (await service.refresh("cfg"))["stale"]
    finally:
        await service.close()


@pytest.mark.anyio
async def test_optional_overview_failure_preserves_power_with_scoped_diagnostic() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/overview"):
            return httpx.Response(503, json={"detail": "outage"})
        if request.url.path.endswith("/devices"):
            return httpx.Response(200, json={"devices": []})
        if request.url.path.endswith("/power"):
            return httpx.Response(200, json={"power": {"timestamp": NOW.isoformat(), "unit": "W", "measurements": [{"type": "production", "value": 900}]}})
        return httpx.Response(200, json={"site": {"id": 1}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = SolarEdgeV2Client(http_client=http, clock=FrozenClock(NOW))
    await client.authenticate(config("cfg", 1))
    reading = await client.read(include_summary=True)
    assert reading.production_power_w == 900
    assert reading.partial_failures == ("overview",)
    await http.aclose()


@pytest.mark.anyio
async def test_restored_summary_fingerprint_prevents_duplicate_historical_sample(monkeypatch) -> None:
    deliveries = []
    monkeypatch.setattr("solar_edge.service.schedule_telemetry_delivery", lambda **kwargs: deliveries.append(kwargs))
    service = SolarEdgeRuntimeService(
        registry=Registry(), runtime=SimpleNamespace(process_state=object(), auth=object()),
        telemetry=object(), client_factory=GoodClient, clock=FrozenClock(NOW),
    )
    fingerprint = ("2026-11-28T12:00:00+00:00", 5.0)
    await service.configure(
        config("cfg", 1), {"config_id": "cfg", "device_id": "solaredge-site-1"},
        last_summary_fingerprint=fingerprint,
    )
    assert len(deliveries) == 1
    assert "today_energy_kwh" not in deliveries[0]["metrics"]
    await service.close()
