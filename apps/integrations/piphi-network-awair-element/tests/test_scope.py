import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from piphi_runtime_kit_python import AutomationActionResult, SQLiteAutomationIdempotencyStore

from com_piphi_await_element.app import app
from com_piphi_await_element.contract.command import router as commands
from com_piphi_await_element.contract.config import routes
from com_piphi_await_element.lib import lifespan
from com_piphi_await_element.lib.schemas import AwairElement, RuntimeConfigSnapshot

HEADERS = {"X-PiPhi-Integration-Token": "unit-token", "X-Container-Id": "unit"}
CONFIG = {"id": "one", "device_identity": "AWAIR-ELEM-123", "device_ip": "192.168.1.20"}
INSTALLED = "21754e63-6fcc-49b1-9ac2-0fe50ff00a76"


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "unit")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "unit-token")
    monkeypatch.setattr(routes.runtime_data, "connector", lambda *_: pytest.fail("device access"))
    monkeypatch.setattr(lifespan, "AsyncZeroconf", lambda: pytest.fail("mDNS activated"))
    monkeypatch.setattr(routes.runtime_context.auth, "container_id", "")
    monkeypatch.setattr(routes.runtime_context.auth, "internal_token", "")
    monkeypatch.setattr(routes, "schedule_telemetry_delivery", lambda **_: None)


@pytest.mark.anyio
@pytest.mark.parametrize("source", ["config", "config/sync", "configs/sync", "core"])
async def test_managed_config_round_trip(monkeypatch, source):
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALLED)
    device = SimpleNamespace(close=AsyncMock(), latest=AsyncMock(return_value={"timestamp": routes._now()}))
    monkeypatch.setattr(routes.runtime_data, "connector", AsyncMock(return_value=device))
    scope = {"container_id": "unit", "integration_id": INSTALLED,
             "containerId": "unit", "integrationId": INSTALLED}
    config = {**CONFIG, **scope, "config_id": "one", "configId": "one", "device_id": "core"}
    if source == "configs/sync":
        scope = {"containerId": "unit", "integrationId": INSTALLED}
        config = {**CONFIG, **scope, "configId": "one"}
    headers = {**HEADERS, "X-PiPhi-Integration-Id": INSTALLED}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers) as api:
            if source == "core":
                rows = [{**scope, "config_id": "one", "config_data": config}]
                async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=rows))) as core:
                    await lifespan.startup_sync(routes.runtime_context, core)
            else:
                payload = config if source == "config" else {**scope, "schema_version": 1, "configs": [config]}
                assert (await api.post("/" + source, json=payload)).status_code == 200
            assert routes.registry.get("one")["integration_id"] == INSTALLED
            conflict = {"config_id": "two", "config": config}
            assert (await api.post("/deconfigure", json=conflict)).status_code == 403
            assert routes.registry.ids() == ["one"]
            removal = {"config_id": "one", "config": {**CONFIG, "config_id": "one",
                                                     "container_id": "unit", "integration_id": INSTALLED}}
            assert (await api.post("/deconfigure", json=removal)).status_code == 200
            assert not routes.registry.ids() and not routes.runtime_data.tasks
            device.close.assert_awaited_once()
    finally:
        await routes.remove_device_config("one")


@pytest.mark.anyio
async def test_core_restore_checks_outer_row_before_projection(monkeypatch):
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALLED)
    restore = AsyncMock()
    monkeypatch.setattr(lifespan, "restore_runtime_config_snapshot", restore)
    row = {"container_id": "unit", "config_id": "one", "config_data": {**CONFIG, "integrationId": INSTALLED}}
    for other in [{"configId": "two"}, {"config_id": "two"}, {"integration_id": "foreign"}]:
        rows = [row, {**row, **other}]
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=rows))) as core:
            await lifespan.startup_sync(routes.runtime_context, core)
        restore.assert_not_awaited()


@pytest.mark.anyio
async def test_managed_rejects_ambiguous_or_package_scope(monkeypatch):
    from com_piphi_await_element.lib.scope import INTEGRATION_ID

    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALLED)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=HEADERS) as api:
        assert (await api.get("/state", headers={"X-Integration-Id": INTEGRATION_ID})).status_code == 403
        for bad in [{"integration_id": INTEGRATION_ID}, {"integration_id": INSTALLED, "integrationId": None},
                    {"config_id": "one", "configId": "two"}, {"integrationId": "other"}]:
            body = {"container_id": "unit", "configs": [CONFIG, {**CONFIG, **bad}]}
            assert (await api.post("/config/sync", json=body)).status_code == 403
        raw = '{"integration_id":"%s","integration_id":"%s"}' % (INSTALLED, INSTALLED)
        assert (await api.post("/config", content=raw)).status_code == 403


@pytest.mark.anyio
@pytest.mark.parametrize("missing", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_unprovisioned_cannot_activate(monkeypatch, missing):
    monkeypatch.delenv(missing)
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/entities", headers=HEADERS)).status_code == 503
    async with lifespan.lifespan(app):
        pass


@pytest.mark.anyio
async def test_headers_raw_aliases_and_nested_scope_precede_dispatch():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for name in HEADERS:
            assert (await client.get("/state", headers=[*HEADERS.items(), (name, "other")])).status_code in (401, 403)
        conflicting = {**HEADERS, "X-PiPhi-Container-Id": "other"}
        assert (await client.get("/entities", headers=conflicting)).status_code == 403
        duplicate = b'{"config":{"id":"one","container_id":"other","container_id":"unit"}}'
        assert (await client.post("/deconfigure", headers=HEADERS, content=duplicate)).status_code == 403
        assert (await client.get("/state", headers={"X-PiPhi-Integration-Token": "unit-token"})).status_code == 403
        for path, payload in [
            ("/command", {"command": "refresh", "runtime": {"containerId": "other"}}),
            ("/command", {"command": "refresh", "params": {"containerID": "other"}}),
            ("/config/sync", {"container_id": "unit", "internalToken": "other", "configs": []}),
            ("/deconfigure", {"config": {"id": "one", "integrationId": "other"}}),
            ("/config", {**CONFIG, "container_id": "other"}),
            ("/configs/sync", {"container_id": "unit", "containerId": "other", "configs": []}),
            ("/config/sync", {"container_id": "unit", "configs": [CONFIG, {**CONFIG, "containerId": "other"}]}),
        ]:
            assert (await client.post(path, headers=HEADERS, json=payload)).status_code == 403
    assert not routes.runtime_context.auth.container_id and not routes.runtime_context.auth.internal_token


@pytest.mark.anyio
async def test_restore_preflights_all_scope_before_connect():
    snapshot = RuntimeConfigSnapshot(container_id="unit", configs=[CONFIG, {**CONFIG, "containerId": "other"}])
    with pytest.raises(routes.HTTPException) as exc:
        await routes.restore_runtime_config_snapshot(snapshot)
    assert exc.value.status_code == 403


@pytest.mark.anyio
async def test_startup_requires_core_rows_before_activation(monkeypatch, tmp_path):
    path = tmp_path / "snapshot.json"
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    path.write_text(json.dumps({"container_id": "unit", "configs": [CONFIG]}))
    rows = [{"container_id": "other", "config_data": CONFIG}]
    applied = []

    async def capture(snapshot):
        applied.append(snapshot)

    def core(request):
        assert request.headers["X-Container-Id"] == "unit"
        return httpx.Response(200, json=rows)

    monkeypatch.setattr(lifespan, "restore_runtime_config_snapshot", capture)
    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        await lifespan.startup_sync(routes.runtime_context, client)
        assert not applied
        rows[0]["container_id"] = "unit"
        await lifespan.startup_sync(routes.runtime_context, client)
    assert len(applied) == 1 and applied[0].configs[0].container_id == "unit"


@pytest.mark.anyio
@pytest.mark.parametrize("cancel_startup", [True, False])
async def test_shutdown_owns_browsers_clients_and_pollers(monkeypatch, cancel_startup):
    zc = SimpleNamespace(zeroconf=object(), async_close=AsyncMock())
    browsers = []
    client = SimpleNamespace(close=AsyncMock())
    task = asyncio.create_task(asyncio.sleep(60))

    def browser(*args):
        browsers.append(SimpleNamespace(async_cancel=AsyncMock()))
        return browsers[-1]

    async def startup(*args):
        routes.registry.set("one", {"config_id": "one"})
        routes.runtime_data.clients["one"] = client
        routes.runtime_data.tasks["one"] = task
        if cancel_startup:
            raise asyncio.CancelledError()

    monkeypatch.setattr(lifespan, "startup_sync", startup)
    monkeypatch.setattr(lifespan, "AsyncZeroconf", lambda: zc)
    monkeypatch.setattr(lifespan, "AsyncServiceBrowser", browser)
    try:
        try:
            async with lifespan.lifespan(app):
                assert not cancel_startup
        except asyncio.CancelledError:
            assert cancel_startup
        assert task.cancelled()
        client.close.assert_awaited_once()
        assert not routes.registry.ids()
        if cancel_startup:
            assert not browsers
        else:
            assert len(browsers) == 3
            zc.async_close.assert_awaited_once()
            for resource in browsers:
                resource.async_cancel.assert_awaited_once()
    finally:
        await routes.remove_device_config("one")


@pytest.mark.anyio
async def test_partial_browser_startup_releases_prior_resources(monkeypatch):
    zc = SimpleNamespace(zeroconf=object(), async_close=AsyncMock())
    browser = SimpleNamespace(async_cancel=AsyncMock())
    resources = iter([browser])

    def create_browser(*args):
        item = next(resources, None)
        if item is None:
            raise RuntimeError("failed browser")
        return item

    monkeypatch.setattr(lifespan, "startup_sync", AsyncMock())
    monkeypatch.setattr(lifespan, "AsyncZeroconf", lambda: zc)
    monkeypatch.setattr(lifespan, "AsyncServiceBrowser", create_browser)
    with pytest.raises(RuntimeError, match="failed browser"):
        async with lifespan.lifespan(app):
            pytest.fail("unexpected activation")
    browser.async_cancel.assert_awaited_once()
    zc.async_close.assert_awaited_once()


@pytest.mark.anyio
async def test_cancelled_initial_read_closes_uncommitted_client(monkeypatch):
    client = SimpleNamespace(close=AsyncMock(), latest=AsyncMock(side_effect=asyncio.CancelledError()))
    monkeypatch.setattr(routes.runtime_data, "connector", AsyncMock(return_value=client))
    with pytest.raises(asyncio.CancelledError):
        await routes.restore_device_config(AwairElement(**CONFIG))
    client.close.assert_awaited_once()
    assert not routes.runtime_data.tasks


@pytest.mark.anyio
async def test_offline_restore_does_not_orphan_previous_owner(monkeypatch):
    client = SimpleNamespace(close=AsyncMock(), latest=AsyncMock(return_value={"timestamp": routes._now()}))
    connector = AsyncMock(side_effect=[client, routes.AwairTransportError("unreachable")])
    monkeypatch.setattr(routes.runtime_data, "connector", connector)
    config = AwairElement(**CONFIG)
    await routes.apply_device_config(config)
    old = routes.runtime_data.tasks["one"]
    try:
        await routes.restore_device_config(config)
        assert old.done() or old is routes.runtime_data.tasks["one"]
        client.close.assert_awaited_once()
        assert "one" not in routes.runtime_data.clients
    finally:
        await routes.remove_device_config("one")
        old.cancel()
        await asyncio.gather(old, return_exceptions=True)


@pytest.mark.anyio
async def test_refresh_receipts_are_bound_to_owner_and_target(monkeypatch, tmp_path):
    path = tmp_path / "ledger.sqlite3"
    legacy = SQLiteAutomationIdempotencyStore(path)
    await legacy.put("refresh:shared", AutomationActionResult.success(config_id="foreign", state={"score": 88}))
    monkeypatch.setattr(commands.automation_registry, "idempotency_store", None)
    monkeypatch.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(path))
    calls = []

    async def refresh(config_id):
        calls.append(config_id)
        return {"config_id": config_id, "device_id": f"d-{config_id}", "state": {"score": len(calls)}}

    monkeypatch.setattr(commands, "trigger_refresh", refresh)
    headers = {**HEADERS, "X-PiPhi-Idempotency-Key": "shared"}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for owner, target, score, replay in [
                ("unit", "one", 1, False), ("unit", "one", 1, True),
                ("unit", "two", 2, False), ("other", "two", 3, False),
            ]:
                monkeypatch.setenv("PIPHI_CONTAINER_ID", owner)
                headers["X-Container-Id"] = owner
                if not replay:
                    routes.registry.set(target, {"config_id": target, "device_id": f"d-{target}", "container_id": owner})
                body = {"command": "refresh", "target": {"config_id": target}}
                result = (await client.post("/command", headers=headers, json=body)).json()
                assert result["config_id"] == target and result["state"]["score"] == score
                assert result["replayed"] is replay
            conflict = {**body, "config_id": "two", "target": {"config_id": "one"}}
            assert (await client.post("/command", headers=headers, json=conflict)).status_code == 409
        assert calls == ["one", "two", "two"]
        assert (await legacy.get("refresh:shared")).result["config_id"] == "foreign"
    finally:
        for key in ("one", "two"):
            routes.registry.remove(key)


@pytest.mark.anyio
@pytest.mark.parametrize("phase", ["connect", "read", "failure", "remove"])
async def test_retired_refresh_cannot_publish_or_evict_new_client(monkeypatch, phase):
    config = AwairElement(**CONFIG)
    entered, resume = asyncio.Event(), asyncio.Event()
    deliveries = []
    monkeypatch.setattr(routes, "schedule_telemetry_delivery", lambda **kw: deliveries.append(kw))

    async def delayed_read():
        entered.set()
        await resume.wait()
        if phase == "failure":
            raise routes.AwairTransportError("unreachable")
        return {"timestamp": routes._now(), "score": 1}

    old = SimpleNamespace(close=AsyncMock(), latest=AsyncMock(side_effect=delayed_read))
    new = SimpleNamespace(close=AsyncMock(), latest=AsyncMock(return_value={"timestamp": routes._now(), "score": 99}))

    async def delayed_connect(_):
        entered.set()
        await resume.wait()
        return old

    monkeypatch.setattr(routes.runtime_data, "connector", delayed_connect)
    routes.runtime_data.configs["one"] = config
    routes.registry.set("one", {"config_id": "one", "device_id": routes.stable_device_id(config.device_identity)})
    if phase != "connect":
        routes.runtime_data.clients["one"] = old
    task = asyncio.create_task(routes.trigger_refresh("one"))
    try:
        async with asyncio.timeout(3):
            await entered.wait()
            if phase == "remove":
                await routes.remove_device_config("one")
            else:
                monkeypatch.setattr(routes.runtime_data, "connector", AsyncMock(return_value=new))
                await routes.apply_device_config(config)
            deliveries.clear()
            resume.set()
            with pytest.raises(routes.HTTPException) as exc:
                await task
            assert exc.value.status_code == 409
            assert not deliveries
            old.close.assert_awaited_once()
            if phase == "remove":
                assert "one" not in routes.registry.state_snapshots
            else:
                assert routes.runtime_data.clients["one"] is new
                assert routes.registry.state_snapshots["one"]["state"]["score"] == 99
    finally:
        resume.set()
        await asyncio.gather(task, return_exceptions=True)
        await routes.remove_device_config("one")


@pytest.mark.anyio
@pytest.mark.parametrize("pause", ["get", "put"])
async def test_replacement_fences_command_receipts_during_ledger_io(monkeypatch, tmp_path, pause):
    ledger = SQLiteAutomationIdempotencyStore(tmp_path / "commands.sqlite3")
    monkeypatch.setattr(commands.automation_registry, "idempotency_store", ledger)
    headers = {**HEADERS, "X-PiPhi-Idempotency-Key": "retry"}
    request = {"command": "refresh", "config_id": "one"}
    config = AwairElement(**CONFIG)
    old = SimpleNamespace(close=AsyncMock(), latest=AsyncMock(return_value={"timestamp": routes._now(), "score": 1}))
    new = SimpleNamespace(close=AsyncMock(), latest=AsyncMock(return_value={"timestamp": routes._now(), "score": 99}))
    monkeypatch.setattr(routes.runtime_data, "connector", AsyncMock(side_effect=[old, new]))
    await routes.apply_device_config(config)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers) as client:
            if pause == "get":
                assert (await client.post("/command", json=request)).status_code == 200
            original = getattr(ledger, pause)

            async def replace_during_io(*args):
                result = await original(*args)
                await routes.apply_device_config(config)
                return result

            with monkeypatch.context() as patch:
                patch.setattr(ledger, pause, replace_during_io)
                assert (await client.post("/command", json=request)).status_code == 409
            result = (await client.post("/command", json=request)).json()
            assert not result["replayed"] and result["state"]["score"] == 99
    finally:
        await routes.remove_device_config("one")
