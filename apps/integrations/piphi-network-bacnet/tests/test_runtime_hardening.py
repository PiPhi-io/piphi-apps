from __future__ import annotations

import asyncio
import httpx
import pytest
from unittest.mock import AsyncMock

from piphi_network_bacnet import lifecycle, state
from piphi_runtime_kit_python import schedule_telemetry_delivery
from piphi_network_bacnet.routes import config as config_routes

from piphi_network_bacnet.bacnet_client import BacnetReadError
from piphi_network_bacnet.main import app
from piphi_network_bacnet.schemas import DeviceConfig
from piphi_network_bacnet.state import (
    next_poll_delay,
    poll_once,
    registry,
    runtime_configs,
)


def config(**updates) -> DeviceConfig:
    values = {
        "id": "senseedge-hardening",
        "container_id": "container",
        "host": "192.0.2.20",
        "device_instance": 1234,
        "local_address": "192.0.2.10/24",
        "alias": "Original",
    }
    values.update(updates)
    return DeviceConfig.model_validate(values)


@pytest.mark.anyio
async def test_only_health_is_public_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.get("/health")).status_code == 200
        for method, path in (
            ("GET", "/diagnostics"),
            ("POST", "/discover"),
            ("POST", "/config"),
            ("POST", "/config/sync"),
            ("POST", "/deconfigure"),
            ("POST", "/deconfigure/example"),
            ("GET", "/ui-config"),
            ("GET", "/entities"),
            ("GET", "/state"),
            ("GET", "/contract"),
            ("GET", "/events"),
            ("POST", "/telemetry/example"),
            ("POST", "/telemetry/device/example/example"),
            ("POST", "/command"),
        ):
            response = await client.request(method, path)
            assert response.status_code == 503, (method, path, response.text)


@pytest.mark.anyio
async def test_runtime_token_is_compared_before_route_handling(
    monkeypatch: pytest.MonkeyPatch, runtime_headers,
) -> None:
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-secret")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.get("/entities")).status_code == 401
        assert (
            await client.get(
                "/entities", headers={"X-PiPhi-Integration-Token": "wrong"}
            )
        ).status_code == 401
        assert (
            await client.get(
                "/entities",
                headers=runtime_headers,
            )
        ).status_code == 200


@pytest.mark.anyio
async def test_failed_reconfigure_preserves_active_config_and_snapshot(
    fake_bacnet_reader, runtime_headers,
) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", headers=runtime_headers) as client:
        initial = await client.post("/config", json=config().model_dump(mode="json"))
        assert initial.status_code == 200
        before = dict(registry.state_snapshots["senseedge-hardening"])

        fake_bacnet_reader.error = BacnetReadError("candidate did not answer")
        replacement = await client.post(
            "/config",
            json=config(alias="Replacement").model_dump(mode="json"),
        )

    assert replacement.status_code == 422
    assert runtime_configs["senseedge-hardening"].alias == "Original"
    assert registry.get("senseedge-hardening")["alias"] == "Original"
    assert registry.state_snapshots["senseedge-hardening"] == before


@pytest.mark.anyio
async def test_failed_poll_retains_last_good_values_and_deduplicates_transitions(
    fake_bacnet_reader, runtime_headers,
) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", headers=runtime_headers) as client:
        response = await client.post("/config", json=config().model_dump(mode="json"))
        assert response.status_code == 200

    fake_bacnet_reader.error = BacnetReadError("device unavailable")
    assert await poll_once("senseedge-hardening") is False
    assert await poll_once("senseedge-hardening") is False
    stale = registry.state_snapshots["senseedge-hardening"]["state"]
    assert stale["connected"] is False
    assert stale["stale"] is True
    assert stale["metrics"]["pm2_5_ug_m3"] == 12.5
    assert [event["event_type"] for event in registry.recent_events].count(
        "runtime.device.unavailable"
    ) == 1

    fake_bacnet_reader.error = None
    assert await poll_once("senseedge-hardening") is True
    assert await poll_once("senseedge-hardening") is True
    current = registry.state_snapshots["senseedge-hardening"]["state"]
    assert current["connected"] is True
    assert current["stale"] is False
    assert [event["event_type"] for event in registry.recent_events].count(
        "runtime.device.recovered"
    ) == 1


def test_poll_backoff_is_exponential_jittered_and_capped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("piphi_network_bacnet.state.random.uniform", lambda low, high: high)
    assert next_poll_delay(30, 1) == 66.0
    assert next_poll_delay(30, 2) == 132.0
    assert next_poll_delay(60, 20) == 900.0


@pytest.mark.anyio
async def test_reconfigure_cannot_replace_active_client_interface(
    fake_bacnet_reader, runtime_headers,
) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", headers=runtime_headers) as client:
        assert (
            await client.post("/config", json=config().model_dump(mode="json"))
        ).status_code == 200
        response = await client.post(
            "/config",
            json=config(
                host="192.0.3.20",
                local_address="192.0.3.10/24",
                alias="Unsafe replacement",
            ).model_dump(mode="json"),
        )

    assert response.status_code == 422
    assert runtime_configs["senseedge-hardening"].alias == "Original"


@pytest.mark.anyio
@pytest.mark.parametrize("missing", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_requests_cannot_provision_or_reuse_auth(monkeypatch, runtime_headers, missing):
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    monkeypatch.delenv(missing)
    monkeypatch.setattr(state.runtime.auth, "container_id", "container")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "runtime-secret")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/state?refresh=true", headers=runtime_headers)).status_code == 503


@pytest.mark.anyio
async def test_raw_scope_rejected_before_any_config_change(monkeypatch, runtime_headers):
    apply = AsyncMock()
    monkeypatch.setattr(config_routes, "apply_config", apply)
    monkeypatch.setattr(state.runtime.auth, "container_id", "unchanged")
    headers = list(runtime_headers.items())
    payload = config().model_dump_json()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for bad in (headers[1:], headers + [headers[0]], headers + [headers[1]],
                    [("X-Container-Id", "other"), headers[1]]):
            assert (await client.get("/state", headers=bad)).status_code == 401
        for path, raw in (
            ("/config?containerId=other", payload),
            ("/config", payload[:-1] + ',"containerId":"other"}'),
            ("/config", payload[:-1] + ',"container_id":"container"}'),
            ("/config/sync", '{"container_id":"container","configs":[' + payload + ','
             + payload[:-1] + ',"target":{"containerId":"other"}}]}'),
        ):
            response = await client.post(path, content=raw, headers={**runtime_headers, "Content-Type": "application/json"})
            assert response.status_code == 401, path
        assert state.runtime.auth.container_id == "unchanged"
        apply.assert_not_awaited()
        response = await client.post("/config/sync", headers=runtime_headers, json={
            "containerId": "container", "configs": [config().model_dump(mode="json", exclude={"container_id"})]
        })
        assert response.status_code == 200
        assert apply.await_args.args[0].container_id == "container"
        assert state.runtime.auth.container_id == "unchanged"


@pytest.mark.anyio
async def test_poll_does_not_acquire_after_auth_loss(monkeypatch, runtime_headers, fake_bacnet_reader):
    await state.apply_config(config())
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
    await poll_once("senseedge-hardening")
    assert len(fake_bacnet_reader.calls) == 1


@pytest.mark.anyio
async def test_bad_nested_scope_cannot_remove_live_config(runtime_headers, fake_bacnet_reader):
    await state.apply_config(config())
    before = state.config_sync.get_current_generation()
    candidate = config(id="new").model_dump(mode="json")
    other = {**candidate, "id": "other", "containerId": "foreign"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/config/sync", headers=runtime_headers, json={
            "container_id": "container", "generation": 81, "configs": [candidate, other],
        })
    assert response.status_code == 401
    assert state.registry.ids() == ["senseedge-hardening"]
    assert state.config_sync.get_current_generation() == before
    assert len(fake_bacnet_reader.calls) == 1


@pytest.mark.anyio
async def test_partial_sync_preserves_failed_replacement_and_retries_generation(
    monkeypatch, runtime_headers, fake_bacnet_reader,
):
    await state.apply_config(config(id="withdrawn"))
    await state.apply_config(config(id="retry"))
    old_task = state.poll_tasks["retry"]
    original = fake_bacnet_reader.read_snapshot

    async def selective(candidate):
        if candidate.id == "retry":
            raise BacnetReadError("private failure detail")
        return await original(candidate)

    monkeypatch.setattr(fake_bacnet_reader, "read_snapshot", selective)
    state.config_sync.mark_generation(2)
    payload = {"container_id": "container", "generation": 4, "configs": [
        config(id=name, alias="Updated").model_dump(mode="json") for name in ("retry", "later")
    ]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                 headers=runtime_headers) as api:
        result = await api.post("/config/sync", json=payload)
        assert result.status_code == 503
        partial = result.json()
        assert partial["status"] == "partial" and partial["applied"] == ["later"]
        assert partial["failed"] == ["retry"] and partial["removed"] == ["withdrawn"]
        assert set(partial["active_config_ids"]) == {"retry", "later"}
        assert partial["generation"] == state.config_sync.get_current_generation() == 2
        assert "private failure detail" not in result.text
        assert state.poll_tasks["retry"] is old_task and not old_task.done()
        assert state.registry.get("retry")["alias"] == "Original"
        stale = await api.post("/config/sync", json={**payload, "generation": 3, "configs": []})
        assert stale.json()["status"] == "stale_ignored"
        assert set(state.registry.ids()) == {"retry", "later"}
        monkeypatch.setattr(fake_bacnet_reader, "read_snapshot", original)
        retry = await api.post("/config/sync", json=payload)
        assert retry.status_code == 200 and retry.json()["status"] == "synced"
        assert retry.json()["generation"] == state.config_sync.get_current_generation() == 4
        assert state.registry.get("retry")["alias"] == "Updated"


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["container", "token"])
async def test_rotation_fences_registry_removal_and_queued_delivery(
    monkeypatch, runtime_headers, fake_bacnet_reader, change,
):
    sender = AsyncMock()
    monkeypatch.setattr(state, "schedule_telemetry_delivery", schedule_telemetry_delivery)
    monkeypatch.setattr(type(state.telemetry), "send_metrics", sender)
    await state.apply_config(config(id="private-id"))
    await asyncio.gather(*state.runtime.process_state.background_tasks)
    sender.assert_awaited_once()
    sender.reset_mock()
    assert await state.poll_once("private-id")
    if change == "container":
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "new")
        runtime_headers["X-Container-Id"] = "new"
    else:
        monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "new")
        runtime_headers["X-PiPhi-Integration-Token"] = "new"
    await asyncio.gather(*state.runtime.process_state.background_tasks)
    sender.assert_not_awaited()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                 headers=runtime_headers) as api:
        for path in ("/state", "/entities", "/events", "/diagnostics"):
            response = await api.get(path)
            assert response.status_code == 503 and "private-id" not in response.text
        assert (await api.post("/deconfigure/private-id")).status_code == 503
    assert not await state.remove_config("private-id")
    assert state.registry.ids() == ["private-id"]
    assert not await state.poll_once("private-id")
    assert len(fake_bacnet_reader.calls) == 2


@pytest.mark.anyio
async def test_repeated_lifespan_isolates_registry_and_generation(monkeypatch, runtime_headers, fake_bacnet_reader):
    async with lifecycle.lifespan(app):
        await state.apply_config(config(id="old"))
        state.config_sync.mark_generation(8)
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "next")
    async with lifecycle.lifespan(app):
        assert not state.registry.ids() and not state.registry.recent_events
        assert not state.runtime_configs and not state.poll_tasks and not state.poll_status
        assert state.config_sync.get_current_generation() is None
        await state.apply_config(config(id="next", container_id="next"))
        assert state.registry.ids() == ["next"]
