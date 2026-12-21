import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from test_normalization import provider_payload

from piphi_network_daikin_onecta import state
from piphi_network_daikin_onecta.main import app
from piphi_network_daikin_onecta.onecta import OnectaClient
from piphi_network_daikin_onecta.schemas import DeviceConfig


@pytest.mark.anyio
@pytest.mark.parametrize(
    "case,outcome",
    [
        ("old", "pending"),
        ("matching_no_time", "pending"),
        ("matching_stale_time", "pending"),
        ("matching_null_time", "pending"),
        ("offline", "unknown"),
        ("gateway_offline", "unknown"),
        ("missing_value", "unknown"),
        ("wrong_point", "unknown"),
        ("wrong_mode", "unknown"),
        ("duplicate", "unknown"),
        ("read_timeout", "unknown"),
        ("reauth", "unknown"),
        ("patch_timeout", "unknown"),
        ("quota", "pending"),
        ("denied", "rejected"),
        ("limited", "rejected"),
    ],
)
async def test_cloud_readback_is_not_device_confirmation(monkeypatch, case, outcome):
    methods = []
    published = []
    secret = "synthetic-canary"

    def provider(request):
        methods.append(request.method)
        if len(methods) == 1:
            return httpx.Response(200, json=provider_payload())
        if request.method == "PATCH":
            if case == "patch_timeout":
                raise httpx.ReadTimeout(secret)
            if case == "denied":
                return httpx.Response(403, text=secret)
            if case == "limited":
                return httpx.Response(429, headers={"Retry-After": "4100"}, text=secret)
            headers = {"X-RateLimit-Remaining-Minute": "0"} if case == "quota" else {}
            return httpx.Response(202, headers=headers)
        if case == "read_timeout":
            raise httpx.ReadTimeout(secret)
        if case == "reauth":
            return httpx.Response(401, text=secret)
        payload = provider_payload(connected=case != "offline")
        if case == "gateway_offline":
            payload[0]["isCloudConnectionUp"] = False
        points = payload[0]["managementPoints"]
        point = points[0]
        modes = point["temperatureControl"]["value"]["operationModes"]
        if case != "old":
            modes["heating"]["setpoints"]["roomTemperature"]["value"] = 22.0
        if case in {"matching_stale_time", "matching_null_time"}:
            timestamp = "2001-01-01T00:00:00Z" if case == "matching_stale_time" else None
            payload[0]["lastUpdateReceived"] = timestamp
            point["temperatureControl"]["updatedAt"] = timestamp
            modes["heating"]["setpoints"]["roomTemperature"]["timestamp"] = timestamp
        if case == "missing_value":
            del modes["heating"]["setpoints"]["roomTemperature"]["value"]
        if case == "wrong_mode":
            point["operationMode"]["value"] = "cooling"
            modes["cooling"] = modes.pop("heating")
        if case == "wrong_point":
            point["embeddedId"] = "another-room"
        if case == "duplicate":
            points.append(point)
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(
        state.runtime_data,
        "client_factory",
        lambda token: OnectaClient(token, transport=httpx.MockTransport(provider)),
    )
    monkeypatch.setattr(
        state, "schedule_telemetry_delivery", lambda **kw: published.append(kw["metrics"])
    )
    config = DeviceConfig(
        id="readback", oauth_subject="test", access_token=secret, enable_climate_control=True
    )
    await state.apply_config(config)
    try:
        entry = state.registry.get(config.id)
        last_good = entry["last_success_at"]
        before = time.monotonic()
        device = entry["climate_points"][0]["device_id"]
        payload = {
            "command": "set_target_temperature",
            "target": {"config_id": config.id, "device_id": device},
            "params": {"target_temperature_c": 22.0},
            "idempotency_key": uuid4().hex,
        }
        state.registry.recent_events.clear()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
            headers={"X-Container-Id": "owned", "X-PiPhi-Integration-Token": "test-token"},
        ) as client:
            first = (await client.post("/command", json=payload)).json()
            replay = (await client.post("/command", json=payload)).json()
            different_value = {**payload, "params": {"target_temperature_c": 23.0}}
            conflict = (await client.post("/command", json=different_value)).json()
            different_target = {**payload, "device_id": "other"}
            wrong = (await client.post("/command", json=different_target)).json()
        stored = state.registry.state_snapshots[config.id]["state"]
        surfaces = (first, replay, conflict, wrong, stored, published, entry, state.registry.recent_events)
        assert secret not in repr(surfaces)
        assert "gateway-private-id" not in repr(surfaces)
        assert first["status"] == "failed"
        assert first["retryable"] is False
        assert replay["replayed"] is True
        assert methods == (
            ["GET", "PATCH"] if case in {"denied", "limited", "quota", "patch_timeout"}
            else ["GET", "PATCH", "GET"]
        )
        if case == "denied":
            assert "permission_denied" in first["error"]
        if case == "limited":
            assert first["error"] == "rate_limited"
            assert first["metadata"]["retry_after_seconds"] == 4100
            assert entry["next_poll_at"] >= before + 4100
            with pytest.raises(HTTPException, match="rate_limited"):
                await state.set_target_temperature(config.id, device, 22.5)
            await state.refresh_entry(entry)
            assert methods == ["GET", "PATCH"]
        assert first["metadata"]["outcome"] == replay["metadata"]["outcome"] == outcome
        assert "outcome" not in conflict["metadata"]
        assert conflict["error"] == wrong["error"] == "idempotency_key_conflict"
        if outcome == "unknown":
            assert stored["devices"][0]["stale"] is True
            with pytest.raises(HTTPException, match="unavailable"):
                await state.set_target_temperature(config.id, device, 22.0)
            assert methods.count("PATCH") == 1
        if case == "reauth":
            assert entry["next_poll_at"] == float("inf")
        changed = [
            e for e in state.registry.recent_events
            if e["event_type"] == "onecta.target_temperature.changed"
        ]
        assert not changed
        assert entry["last_success_at"] == last_good
        assert stored["devices"][0]["target_temperature_c"] == 21.0
        assert len(published) == 1
        assert published[-1]["target_temperature_c"] == 21.0
        if case == "patch_timeout":
            refreshed = await state.refresh_entry(entry)
            assert refreshed["devices"][0]["stale"] is False
            assert methods == ["GET", "PATCH", "GET"]
    finally:
        await state.remove_config(config.id)


@pytest.mark.anyio
async def test_validation_rejection_cannot_be_replayed_for_another_value():
    payload = {
        "command": "set_target_temperature",
        "target": {"config_id": "missing", "device_id": "test"},
        "params": {"target_temperature_c": 22.0},
        "idempotency_key": uuid4().hex,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
        headers={"X-Container-Id": "owned", "X-PiPhi-Integration-Token": "test-token"},
    ) as client:
        first = (await client.post("/command", json=payload)).json()
        assert "unknown_configuration" in first["error"]
        payload["params"]["target_temperature_c"] = 23
        conflict = (await client.post("/command", json=payload)).json()
        assert conflict["error"] == "idempotency_key_conflict"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "phase,status,headers,delay",
    [
        ("setup", 200, {"X-RateLimit-Remaining-Minute": "0"}, 60),
        ("refresh", 200, {"X-RateLimit-Remaining-Day": "0"}, 3600),
        ("refresh", 429, {"Retry-After": "120"}, 120),
        ("refresh", 429, {}, 300),
        ("patch", 202, {"X-RateLimit-Remaining-Minute": "0"}, 60),
        ("patch", 204, {"Retry-After": "100"}, 100),
        ("readback", 200, {"X-RateLimit-Remaining-Day": "0", "Retry-After": "30"}, 3600),
        ("readback", 200, {"Retry-After": "150"}, 150),
        ("readback", 429, {"Retry-After": "4100"}, 4100),
        ("readback", 429, {"X-RateLimit-Remaining-Day": "0", "Retry-After": "15"}, 3600),
    ],
)
async def test_account_cooldown_blocks_other_device_and_manual_refresh(
    monkeypatch, phase, status, headers, delay
):
    clock = 1000
    monkeypatch.setattr(state, "time", SimpleNamespace(monotonic=lambda: clock))
    methods = []
    limited_call = {"setup": 1, "refresh": 2, "patch": 2, "readback": 3}[phase]
    devices = provider_payload()
    points = devices[0]["managementPoints"]
    points.append({**points[0], "embeddedId": "second"})

    def provider(request):
        methods.append(request.method)
        if len(methods) == limited_call:
            return httpx.Response(status, headers=headers, json=devices if status == 200 else None)
        return httpx.Response(200, json=devices)

    monkeypatch.setattr(
        state.runtime_data, "client_factory",
        lambda token: OnectaClient(token, transport=httpx.MockTransport(provider)),
    )
    config = DeviceConfig(
        id="limited", oauth_subject="test", access_token="synthetic",
        enable_climate_control=True, poll_interval_seconds=300,
    )
    await state.apply_config(config)
    try:
        entry = state.registry.get(config.id)
        first, second = entry["climate_points"]
        if phase == "refresh":
            await state.refresh_entry(entry)
        elif phase != "setup":
            await state.set_target_temperature(config.id, first["device_id"], 22.0)
        assert len(methods) == limited_call
        clock += delay - 1
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
            headers={"X-Container-Id": "owned", "X-PiPhi-Integration-Token": "test-token"},
        ) as client:
            write = await client.post("/command", json={
                "command": "set_target_temperature",
                "target": {"config_id": config.id, "device_id": second["device_id"]},
                "params": {"target_temperature_c": 23.0},
                "idempotency_key": uuid4().hex,
            })
            refresh = await client.post("/command", json={"command": "refresh", "config_id": config.id})
        assert len(methods) == limited_call
        assert write.json()["error"] == refresh.json()["error"] == "rate_limited"
        assert write.json()["metadata"]["retry_after_seconds"] == 1
        assert entry["next_poll_at"] >= clock + 1
        clock += 1
        assert (await state.refresh_entry(entry))["connected"] is True
        assert len(methods) == limited_call + 1
    finally:
        await state.remove_config(config.id)
