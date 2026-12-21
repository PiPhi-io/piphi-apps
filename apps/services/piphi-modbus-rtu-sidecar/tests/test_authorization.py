import json
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from piphi_modbus_rtu_sidecar import lifecycle, state
from piphi_modbus_rtu_sidecar.main import app


@pytest.fixture(autouse=True)
def isolated_identity(monkeypatch, scripted_session_factory):
    for name in (
        "PIPHI_MODBUS_SIDECAR_TOKEN", "PIPHI_INTEGRATION_INTERNAL_TOKEN",
        "PIPHI_CONTAINER_ID", "PIPHI_ENV", "ENVIRONMENT",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(state, "session_factory", scripted_session_factory)


@pytest.mark.anyio
@pytest.mark.parametrize("environment", ["", "development", "test", "production"])
async def test_unprovisioned_routes_have_no_effects(
    environment, monkeypatch, sidecar_config, scripted_session_factory
):
    monkeypatch.setenv("PIPHI_ENV", environment)
    config = sidecar_config("denied").model_dump(mode="json")
    events = list(state.registry.recent_events)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        try:
            for path, payload in [
                ("/config", config),
                ("/config/sync", {"container_id": "other", "configs": [config]}),
                ("/command", {"command": "refresh"}),
                ("/v1/modbus/refresh", {}),
                ("/v1/modbus/write", {"point_id": "value", "value": 1}),
                ("/v1/modbus/write-coils", {"point_ids": ["value"], "values": [True]}),
                ("/deconfigure/denied", {}),
            ]:
                response = await client.post(path, json=payload, headers={"Authorization": "Bearer invented"})
                assert response.status_code == 503, path
            assert (await client.get("/state?refresh=true")).status_code == 503
            assert not scripted_session_factory.sessions
            assert list(state.registry.recent_events) == events
        finally:
            if "denied" in state.controllers:
                await state.remove_config("denied")


@pytest.mark.anyio
@pytest.mark.parametrize("values", [
    [], [b"Basic secret"], [b"Bearer  secret"], [b"Bearer secret "],
    [b"Bearer secret", b"Bearer wrong"], [b"Bearer wrong", b"Bearer secret"],
    [b"Bearer secret", b"Bearer secret"], [b"Bearer secret,Bearer secret"],
    [b"Bearer \xff"], [b"Bearer core"],
])
async def test_invalid_or_ambiguous_bearer_denied(monkeypatch, values):
    monkeypatch.setenv("PIPHI_MODBUS_SIDECAR_TOKEN", "secret")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "core")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/contract", headers=[(b"Authorization", v) for v in values])
    assert response.status_code == 401
    assert "secret" not in response.text


@pytest.mark.anyio
async def test_core_token_cannot_replace_or_double_as_service_bearer(monkeypatch):
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "core")
    bearer = {"Authorization": "bEaReR core"}
    runtime = {"X-Container-Id": "other", "X-PiPhi-Integration-Token": "core"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/contract", headers=bearer)).status_code == 503
        monkeypatch.setenv("PIPHI_MODBUS_SIDECAR_TOKEN", "core")
        assert (await client.get("/contract", headers=bearer)).status_code == 503
        monkeypatch.setenv("PIPHI_MODBUS_SIDECAR_TOKEN", "parent")
        bearer = {"Authorization": "bEaReR parent"}
        assert (await client.get("/contract", headers=bearer)).status_code == 200
        for headers in (runtime, bearer | runtime, bearer | {"X-Container-Id": "other"}):
            assert (await client.get("/contract", headers=headers)).status_code == 401


@pytest.mark.anyio
@pytest.mark.parametrize("dedicated,internal,container", [
    ("", "", ""), ("parent", "", "bus"), ("", "core", ""),
    (" ", "core", "bus"), ("invalid,token", "core", "bus"), ("", "core", "bus"),
    ("core", "core", "bus"), (" parent ", "core", "bus"),
    ("replace-with-a-long-random-token", "core", "bus"),
])
async def test_unprovisioned_startup_never_loads_snapshot(monkeypatch, dedicated, internal, container):
    monkeypatch.setenv("PIPHI_MODBUS_SIDECAR_TOKEN", dedicated)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", internal)
    monkeypatch.setenv("PIPHI_CONTAINER_ID", container)
    monkeypatch.setattr(state.runtime.auth, "container_id", container)
    monkeypatch.setattr(state.runtime.auth, "internal_token", internal)
    monkeypatch.setattr(Path, "read_bytes", lambda _: pytest.fail("snapshot read"))
    client = AsyncMock()
    await lifecycle.startup_sync(state.runtime, client)
    client.get.assert_not_awaited()


@pytest.fixture
def managed_bus(monkeypatch, tmp_path, bearer_headers):
    path = tmp_path / "snapshot.json"
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "bus")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "core")
    monkeypatch.setattr(state.runtime.auth, "container_id", "bus")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "core")
    return path


@pytest.mark.anyio
async def test_restore_rechecks_provisioning_before_opening_bus(
    monkeypatch, sidecar_config, scripted_session_factory, managed_bus
):
    config = sidecar_config("cached", container_id="bus").model_dump(mode="json")

    def restore(request):
        monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
        return httpx.Response(200, json=[{"config_data": config}])

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(restore)) as client:
            await lifecycle.startup_sync(state.runtime, client)
        assert not scripted_session_factory.sessions
        assert state.registry.get("cached") is None
    finally:
        if "cached" in state.controllers:
            await state.remove_config("cached")


@pytest.mark.anyio
async def test_parent_configuration_cannot_rebind_core_identity(monkeypatch, sidecar_config, bearer_headers):
    monkeypatch.setattr(state.runtime.auth, "container_id", "sidecar")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "core")
    config = sidecar_config("scoped", container_id="parent")
    delivery = AsyncMock()
    monkeypatch.setattr(type(state.telemetry), "send_metrics", delivery)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        try:
            response = await client.post("/config", json=config.model_dump(mode="json"), headers=bearer_headers)
            assert response.status_code == 200
            assert state.runtime.auth.resolve() == ("sidecar", "core")
            before = await client.get("/events", headers=bearer_headers)
            assert before.status_code == 200
            for path in ("/telemetry/example", "/telemetry/device/scoped/example",
                         "/events/example", "/events/device/scoped/example"):
                response = await client.post(path, headers=bearer_headers)
                assert response.status_code == 410
                assert response.json()["ok"] is False
                delivery.assert_not_called()
                assert state.runtime.auth.resolve() == ("sidecar", "core")
            assert (await client.get("/events", headers=bearer_headers)).json() == before.json()
        finally:
            await state.remove_config("scoped")


@pytest.mark.anyio
async def test_token_loss_blocks_active_bus_effects(monkeypatch, sidecar_config, bearer_headers):
    config = sidecar_config("live", writes_enabled=True, registers=[{
        "id": "relay", "name": "Relay", "area": "coil", "address": 0,
        "unit_id": 1, "data_type": "bool", "writable": True,
    }])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=bearer_headers
    ) as client:
        try:
            assert (await client.post("/config", json=config.model_dump(mode="json"))).status_code == 200
            controller = state.get_controller("live")
            before = controller.snapshot()
            monkeypatch.delenv("PIPHI_MODBUS_SIDECAR_TOKEN")
            for path, payload in [
                ("/v1/modbus/write", {"point_id": "relay", "value": True}),
                ("/v1/modbus/write-coils", {"point_ids": ["relay"], "values": [True]}),
                ("/v1/modbus/refresh", {}),
                ("/deconfigure/live", {}),
            ]:
                assert (await client.post(path, json={"config_id": "live", **payload})).status_code == 503
            assert state.get_controller("live").snapshot() == before
            assert controller.session.values == {(1, 0): [False]}
        finally:
            await state.remove_config("live")


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["denied", "lost_reply", "bad_ack"])
async def test_parent_removal_is_inactive_until_sidecar_cleanup(monkeypatch, tmp_path, failure):
    parent = Path(__file__).parents[3] / "integrations" / "piphi-network-modbus" / "src"
    monkeypatch.syspath_prepend(str(parent))
    monkeypatch.setenv("PIPHI_MODBUS_PULSE_JOURNAL_PATH", str(tmp_path / "pulse.sqlite"))
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "parent")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "core")
    monkeypatch.setenv("PIPHI_MODBUS_SIDECAR_TOKEN", "bus-token")
    monkeypatch.delenv("PIPHI_MODBUS_SIDECAR_URL", raising=False)
    from piphi_network_modbus import state as local
    from piphi_network_modbus.main import app as parent_app

    core = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=parent_app), base_url="http://parent",
        headers={"X-Container-Id": "parent", "X-PiPhi-Integration-Token": "core"},
    )
    peer = httpx.ASGITransport(app=app)
    attempts = []

    async def dispatch(request):
        assert request.headers["authorization"] == "Bearer bus-token"
        assert "x-piphi-integration-token" not in request.headers
        if request.url.path != "/deconfigure/target":
            return await peer.handle_async_request(request)
        attempts.append(request.url.path)
        if len(attempts) == 1 and failure == "denied":
            request.headers.pop("authorization")
            return await peer.handle_async_request(request)
        response = await peer.handle_async_request(request)
        await response.aread()
        assert response.json() == {
            "status": "deconfigured", "config_id": "target",
            "removed": len(attempts) == 1 or failure == "denied",
            "metadata": {"remaining_configs": ["sibling"]},
        }
        if len(attempts) == 1:
            if failure == "lost_reply":
                raise httpx.ReadTimeout("private adapter details")
            return httpx.Response(200, json={**response.json(), "config_id": "sibling"})
        return response

    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(dispatch)))
    configs = [{
        "id": key, "host": "sidecar", "transport": "rtu_sidecar",
        "serial_port": f"/dev/serial/by-id/{key}", "writes_enabled": True,
        "points": [{"id": "relay", "name": "Relay", "unit_id": 1, "address": 0,
                    "area": "coil", "data_type": "bool", "writable": True}],
    } for key in ("target", "sibling")]
    async with core:
        try:
            for config in configs:
                result = await core.post("/config", json=config)
                assert result.status_code == 200, result.text
            sibling = state.get_controller("sibling")
            events = list(local.registry.recent_events)
            result = await core.post("/deconfigure/target")
            assert ("target" in state.controllers) == (failure == "denied")
            assert result.status_code == 503, result.text
            assert result.json()["detail"]["retryable"] is True
            assert list(local.registry.recent_events) == events
            assert "private" not in result.text
            assert local.registry.get("target") is None
            for cache in (local.sidecar_clients, local.sidecar_replay, local.point_models, local.composite_models):
                assert "target" not in cache
            with pytest.raises(ValueError, match="sidecar_not_configured"):
                await local.execute_sidecar_command(config_id="target", device_id="target:relay",
                                                    command="set_value", args={"value": True})
            await local.execute_sidecar_command(config_id="sibling", device_id="sibling:relay",
                                                command="set_value", args={"value": True})
            assert sibling.session.values == {(1, 0): [True]}
            assert (await core.post("/config", json=configs[0])).status_code == 409
            assert state.get_controller("sibling") is sibling
            assert local.registry.get("sibling") is not None
            result = await core.post("/deconfigure", json={"configId": "target"})
            assert result.status_code == 200 and result.json()["removed"] is True
            assert len(attempts) == 2 and "target" not in state.controllers
            assert (await core.post("/deconfigure/target")).json()["removed"] is False
            assert len(attempts) == 2 and state.get_controller("sibling") is sibling
        finally:
            for key in ("target", "sibling"):
                await local.remove_config(key)
                if key in state.controllers:
                    await state.remove_config(key)


@pytest.mark.anyio
async def test_current_parent_client_over_in_process_asgi(monkeypatch, sidecar_config):
    parent = Path(__file__).parents[3] / "integrations" / "piphi-network-modbus" / "src"
    monkeypatch.syspath_prepend(str(parent))
    from piphi_network_modbus.sidecar_client import ModbusSidecarClient

    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "core")
    monkeypatch.setenv("PIPHI_MODBUS_SIDECAR_TOKEN", "parent-token")
    monkeypatch.setattr(
        httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.ASGITransport(app=app))
    )
    client = ModbusSidecarClient()
    try:
        await client.configure(sidecar_config("parent-test").model_dump(mode="json"))
        snapshot = await client.snapshot("parent-test")
        assert snapshot["points"][0]["value"] == 42
        await client.deconfigure("parent-test")
        assert "parent-test" not in state.controllers
    finally:
        if "parent-test" in state.controllers:
            await state.remove_config("parent-test")


@pytest.mark.anyio
@pytest.mark.parametrize("source", ["cache", "core", "sync"])
@pytest.mark.parametrize("scope", [
    '"container_id":"other","container_id":"bus"',
    '"container_id":"bus","containerId":"bus"',
    '"container_id":"bus","extra":[{"containerId":"other"}]',
    '"container_id":"bus","extra":{"container_id":"bus","container_id":"bus"}',
])
async def test_restore_rejects_ambiguous_scope_before_projection(
    managed_bus, sidecar_config, scripted_session_factory, bearer_headers, source, scope
):
    config = sidecar_config("scope").model_dump_json(exclude_none=True)
    snapshot = "{" + scope + ',"configs":[' + config + "]}"
    rows = "[{" + scope + ',"config_data":' + config + "}]"
    try:
        if source == "sync":
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post(
                    "/config/sync", content=snapshot,
                    headers={**bearer_headers, "Content-Type": "application/json"},
                )
                assert response.status_code in (401, 422)
        else:
            if source == "cache":
                managed_bus.write_text(snapshot, encoding="utf-8")
            transport = httpx.MockTransport(lambda _: httpx.Response(200, content=rows if source == "core" else "[]"))
            async with httpx.AsyncClient(transport=transport) as client:
                await lifecycle.startup_sync(state.runtime, client)
        assert not scripted_session_factory.sessions
        assert state.registry.get("scope") is None
    finally:
        if "scope" in state.controllers:
            await state.remove_config("scope")


@pytest.mark.anyio
async def test_authenticated_sync_binds_implicit_scope(managed_bus, sidecar_config, bearer_headers):
    config = sidecar_config("sync").model_dump(mode="json", exclude_none=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        try:
            response = await client.post(
                "/config/sync", json={"containerId": "bus", "configs": [config]}, headers=bearer_headers
            )
            assert response.status_code == 200
            assert state.get_controller("sync").config.container_id == "bus"
        finally:
            await state.remove_config("sync")


@pytest.mark.anyio
async def test_public_health_is_static_and_bus_readiness_is_private(sidecar_config, bearer_headers):
    manifest = json.loads((Path(__file__).parents[1] / "manifest.json").read_text())
    expected = {"status": "ok", "integration": {"id": manifest["id"]}, "runtime": {}}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/health")).json() == expected
        await state.apply_config(sidecar_config("healthy"))
        try:
            assert (await client.get("/health")).json() == expected
            assert (await client.get("/diagnostics")).status_code == 401
            details = (await client.get("/diagnostics", headers=bearer_headers)).json()["diagnostics"]
            assert details["ready"] is True
            assert details["active_bus_count"] == details["responsive_bus_count"] == 1
        finally:
            await state.remove_config("healthy")


@pytest.mark.anyio
@pytest.mark.parametrize("message", ["secret_token", "private /dev/serial/secret"])
async def test_operational_errors_do_not_echo_adapter_details(monkeypatch, sidecar_config, bearer_headers, message):
    await state.apply_config(sidecar_config("error"))
    controller = state.get_controller("error")
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", headers=bearer_headers
        ) as client:
            controller.session.read_outcomes.append(ValueError(message))
            response = await client.post("/v1/modbus/refresh", json={})
            assert "secret" not in response.text
            assert "secret" not in (await client.get("/v1/modbus/events")).text
            for path, method, payload in [
                ("refresh", "refresh_all", {}),
                ("write", "write_point", {"point_id": "value", "value": 1}),
                ("write-coils", "write_coils", {"point_ids": ["value"], "values": [True]}),
            ]:
                monkeypatch.setattr(controller, method, AsyncMock(side_effect=ValueError(message)))
                response = await client.post("/v1/modbus/" + path, json=payload)
                assert response.status_code == 400
                assert "secret" not in response.text
    finally:
        await state.remove_config("error")
