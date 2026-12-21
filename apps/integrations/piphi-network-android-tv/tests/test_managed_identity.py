import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from piphi_network_android_tv import lifecycle, state
from piphi_network_android_tv.app import create_app
from piphi_network_android_tv.routes import config

pytestmark = pytest.mark.anyio
HEADERS = {"X-Container-Id": "test-container", "X-PiPhi-Integration-Token": "test-token"}
SCOPE = {"container_id": "test-container", "containerId": "test-container"}
DEVICE = {"id": "test", "host": "192.168.10.12", **SCOPE}


@pytest.fixture
async def boundary(monkeypatch):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "test-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    monkeypatch.setattr(state.runtime.process_state, "current_generation", None)
    apply = AsyncMock()
    monkeypatch.setattr(config, "apply_config", apply)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://test", headers=HEADERS,
    ) as client:
        yield client, apply


@pytest.mark.parametrize("missing", ["both", "PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_no_enrollment_or_restore_without_provisioning(boundary, monkeypatch, missing):
    client, apply = boundary
    auth = state.runtime.auth
    auth.container_id = auth.internal_token = ""
    for name in ("PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"):
        if missing in ("both", name):
            monkeypatch.delenv(name)
    assert (await client.get("/health")).status_code == 200
    for path, body in [("/config", DEVICE), ("/config/sync", {**SCOPE, "configs": [DEVICE]})]:
        assert (await client.post(path, json=body)).status_code == 503
    assert not auth.container_id and not auth.internal_token
    auth.update(container_id="test-container", internal_token="test-token")
    assert (await client.get("/diagnostics")).status_code == 503
    core = AsyncMock()
    await lifecycle.startup_sync(state.runtime, core)
    core.get.assert_not_called()
    apply.assert_not_awaited()


async def test_scope_precedes_device_access_and_validation(boundary):
    client, apply = boundary
    for name, value in HEADERS.items():
        for extra in (value, "other", ""):
            headers = [*HEADERS.items(), (name, extra)]
            assert (await client.post("/config", headers=headers, json=DEVICE)).status_code == 401
        for bad in ("other", value + ",other", ""):
            assert (await client.post("/config", headers={name: bad}, json=DEVICE)).status_code == 401
    for key in SCOPE:
        for value in ("other", None, 1, ""):
            invalid = {**DEVICE, key: value}
            assert (await client.post("/config", json=invalid)).status_code == 401
            batch = {**SCOPE, "configs": [DEVICE, {"id": "bad", "nested": [invalid]}]}
            assert (await client.post("/config/sync", json=batch)).status_code == 401
        raw = '{"%s":"other",' % key + json.dumps(DEVICE)[1:]
        assert (await client.post("/config", content=raw)).status_code == 401
        assert (await client.get("/state", params=[(key, "test-container")] * 2)).status_code == 401
    for path in ("/pairing/start", "/discover", "/command", "/deconfigure", "/telemetry/example"):
        assert (await client.post(path, json={"target": {"containerId": "other"}})).status_code == 401
    invalid = {"id": "bad", "host": "https://private-canary", "password": "credential-canary"}
    response = await client.post("/config/sync", json={**SCOPE, "configs": [DEVICE, invalid]})
    assert response.status_code == 422 and "canary" not in response.text
    apply.assert_not_awaited()
    for scope in (SCOPE, {"containerId": "test-container"}):
        result = await client.post("/config/sync", params=SCOPE, json={**scope, "configs": [DEVICE]})
        assert result.status_code == 200
    assert apply.await_count == 2
    diagnostics = await client.get("/diagnostics")
    assert diagnostics.status_code == 200 and "test-token" not in diagnostics.text


async def test_raw_push_aliases_rejected_before_projection(boundary, monkeypatch):
    client, apply = boundary
    remove = AsyncMock()
    monkeypatch.setattr(config, "remove_config", remove)
    monkeypatch.setattr(state.registry, "entries", {"previous": {"config_id": "previous"}})
    valid = {**DEVICE, "config_id": "test", "configId": "test", "device": {"id": "independent"}}
    for key in ("id", "config_id", "configId"):
        conflict = {**valid, key: "private-canary"}
        for path, body in (
            ("/config", conflict),
            ("/config/sync", {**SCOPE, "configs": [{**DEVICE, "id": "first"}, conflict]}),
            ("/config/sync", {**SCOPE, **conflict, "configs": [valid]}),
            ("/deconfigure", conflict),
        ):
            result = await client.post(path, json=body)
            assert result.status_code == 422 and "private-canary" not in result.text, path
    apply.assert_not_awaited()
    remove.assert_not_awaited()
    assert (await client.post("/config", json=valid)).status_code == 200
    apply.assert_awaited_once()


async def test_mismatched_scope_cannot_cancel_pairing(boundary, monkeypatch):
    client, _ = boundary
    cancel = AsyncMock()
    monkeypatch.setattr(state.pairing_manager, "cancel_pairing", cancel)
    response = await client.request("DELETE", "/pairing/test", json={"containerId": "other"})
    assert response.status_code == 401
    cancel.assert_not_awaited()


@pytest.mark.parametrize("case", ["ok", "denied", "hold", "offline", "empty", "foreign", "invalid", "rotated"])
async def test_only_current_core_batch_is_authoritative(boundary, tmp_path, monkeypatch, caplog, case):
    client, apply = boundary
    path = tmp_path / "configs.json"
    path.write_text(json.dumps({**SCOPE, "configs": [DEVICE], "generation": 900}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    calls = []

    def core(request):
        assert request.headers["X-Container-Id"] == request.url.params["container_id"] == "test-container"
        assert request.headers["X-PiPhi-Integration-Token"] == "test-token"
        calls.append(request.url.path)
        if case == "offline":
            raise httpx.ConnectError("private-canary")
        if case == "rotated":
            monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "rotated")
        rows = [{"config_id": "test", "config_data": {**DEVICE, "config_id": "test", "configId": "test"},
                 "runtime_delivery": {"desired_generation": 7}}]
        if case in ("foreign", "invalid"):
            bad = {"containerId": "other"} if case == "foreign" else {"host": "https://private-canary"}
            rows.append({"config_id": "second", "config_data": {**DEVICE, "id": "second", **bad},
                         "runtime_delivery": {"desired_generation": 7}})
        return httpx.Response({"hold": 409, "denied": 403}.get(case, 200), json=[] if case == "empty" else rows)

    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as peer:
        await lifecycle.startup_sync(state.runtime, peer)
    assert len(calls) == 1 and "private-canary" not in caplog.text
    if case != "ok":
        apply.assert_not_awaited()
        return
    apply.assert_awaited_once()
    for generation, status in [(6, "stale_ignored"), (8, "synced")]:
        body = {**SCOPE, "generation": generation, "configs": [DEVICE]}
        assert (await client.post("/config/sync", json=body)).json()["status"] == status


@pytest.mark.parametrize("key", ["id", "config_id", "configId", "missing", "outer"])
async def test_restore_checks_entire_batch_against_outer_identity(boundary, key):
    _, apply = boundary
    data = {**DEVICE, "id": "b", "config_id": "b", "configId": "b", "extra": {"id": "device"}}
    row = {"config_id": "b", "config_data": data}
    if key == "missing":
        del row["config_id"]
    elif key == "outer":
        row["configId"] = "wrong"
    else:
        data[key] = "wrong"
    rows = [{"config_id": "test", "config_data": DEVICE}, row]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=rows))) as peer:
        await lifecycle.startup_sync(state.runtime, peer)
    apply.assert_not_awaited()


async def test_snapshot_and_direct_mutations_are_serial(boundary, monkeypatch):
    _, apply = boundary
    entered, release = asyncio.Event(), asyncio.Event()
    removed = AsyncMock(return_value=True)
    monkeypatch.setattr(config, "remove_config", removed)
    monkeypatch.setattr(state.registry, "entries", {})

    async def pause(device):
        if device.id == "test":
            entered.set()
            await release.wait()

    apply.side_effect = pause
    snapshot = config.ScopedSnapshot(**SCOPE, generation=9, configs=[DEVICE])
    first = asyncio.create_task(config.sync_config(snapshot))
    await asyncio.wait_for(entered.wait(), 1)
    others = [
        asyncio.create_task(config.sync_config(config.ScopedSnapshot(
            **SCOPE, generation=8, configs=[{**DEVICE, "id": "old"}]))),
        asyncio.create_task(config.configure(config.DeviceConfig(**{**DEVICE, "id": "direct"}))),
        asyncio.create_task(config.deconfigure({"configId": "direct"})),
        asyncio.create_task(config.deconfigure_by_path("test")),
    ]
    await asyncio.sleep(0)
    before = (apply.await_count, removed.await_count)
    release.set()
    _, stale, *_ = await asyncio.wait_for(asyncio.gather(first, *others), 2)
    assert before == (1, 0)
    assert stale.status == "stale_ignored" and state.config_sync.get_current_generation() == 9
    assert apply.await_count == 2 and removed.await_count == 2


async def test_failed_snapshot_retires_prior_and_partial_targets(monkeypatch):
    from test_runtime_service import AdbSessions

    adb = AdbSessions()
    monkeypatch.setattr(state.android_tv_service, "adb", adb)
    monkeypatch.setattr(state.registry, "entries", {})
    monkeypatch.setattr(state.registry, "state_snapshots", {})
    monkeypatch.setattr(state.runtime.process_state, "current_generation", None)
    devices = [{**DEVICE, "id": key, "transport": "adb"} for key in ("first", "bad", "last")]
    await config.sync_config(config.ScopedSnapshot(**SCOPE, generation=2, configs=devices))
    original = adb.configure

    async def replace(device):
        if device.id == "bad":
            raise RuntimeError("private-canary")
        return await original(device)

    monkeypatch.setattr(adb, "configure", replace)
    newer = config.ScopedSnapshot(**SCOPE, generation=4, configs=devices)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()),
                                 base_url="http://test", headers=HEADERS) as client:
        result = await client.post("/config/sync", json=newer.model_dump(exclude_unset=True))
    assert result.status_code == 503 and "private-canary" not in result.text
    assert not state.registry.ids() and set(adb.removed) == {"first", "bad", "last"}
    assert state.config_sync.get_current_generation() == 2
    monkeypatch.setattr(adb, "configure", original)
    older = newer.model_copy(update={"generation": 3})
    assert (await config.sync_config(older)).status == "stale_ignored"
    assert not state.registry.ids()
    assert (await config.sync_config(newer)).status == "synced"
    for key in list(state.registry.ids()):
        await state.remove_config(key)
