import asyncio
import json

import httpx
import pytest
from fastapi import HTTPException
from test_source_monitor import NOW, FakeSourceClient, _page

from piphi_network_washdata import lifecycle, state
from piphi_network_washdata.main import app
from piphi_network_washdata.persistence import CycleStore
from piphi_network_washdata.routes.config import sync_config
from piphi_network_washdata.runtime_auth import ScopedSnapshot

pytestmark = pytest.mark.anyio
CONFIG = {"id": "config-1", "container_id": "container-1", "integration_id": "installed-uuid"}


@pytest.fixture
async def runtime(provisioned, tmp_path, monkeypatch):
    source = FakeSourceClient()
    calls = []

    async def bindings(**kwargs):
        calls.append(kwargs["consumer_config_id"])
        return [source.bindings[0].model_copy(update={"consumer_config_id": calls[-1]})]

    monkeypatch.setattr(source, "list_bindings", bindings)
    monkeypatch.setattr(state, "source_client", source)
    monkeypatch.setattr(state, "store", CycleStore(tmp_path / "state.db"))
    monkeypatch.setattr(state, "_now", lambda: NOW)
    monkeypatch.setattr(
        state, "schedule_telemetry_delivery", lambda **kw: source.deliveries.append(kw)
    )
    state.registry.entries.clear()
    state.registry.state_snapshots.clear()
    state.registry.recent_events.clear()
    state.runtime_data.configs.clear()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://offline"
    ) as client:
        yield client, source, calls


async def test_unprovisioned_and_duplicate_auth_cannot_claim_or_read(
    runtime, provisioned, monkeypatch
):
    client, source, calls = runtime
    monkeypatch.delenv("PIPHI_CONTAINER_ID")
    assert (await client.post("/config", headers=provisioned, json=CONFIG)).status_code == 503
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "container-1")
    for name in provisioned:
        headers = [*provisioned.items(), (name, "second")]
        assert (await client.post("/config", headers=headers, json=CONFIG)).status_code == 401
    for path in ("/events", "/entities", "/state", "/diagnostics"):
        assert (await client.get(path)).status_code == 401
    assert (await client.get("/health")).status_code == 200
    assert not calls and not source.deliveries and not state.runtime.auth.internal_token


@pytest.mark.parametrize(
    "bad",
    [
        '"nested":[{"containerId":"wrong"}]',
        '"container_id":"wrong","container_id":"container-1"',
        '"integrationId":"other"',
        '"configId":"other"',
        '"internalToken":"injected"',
        '"nested":{"config_id":"other"}',
        '"alias":"offline-fixture"',
    ],
)
async def test_entire_raw_batch_checked_before_any_mutation(runtime, provisioned, bad):
    client, source, calls = runtime
    raw = (
        '{"container_id":"container-1","generation":42,"configs":[{"id":"ok"},{"id":"bad",'
        + bad
        + "}]}"
    )
    response = await client.post(
        "/config/sync", content=raw, headers={**provisioned, "Content-Type": "application/json"}
    )
    assert 400 <= response.status_code < 500
    assert "offline-fixture" not in response.text and "injected" not in response.text
    assert not calls and not source.deliveries and not state.registry.ids()
    assert state.runtime.process_state.current_generation is None
    assert not state.runtime.auth.internal_token


async def test_replay_scoped_to_config_intent_and_lifetime(runtime, provisioned, monkeypatch):
    client, source, _ = runtime
    client.headers.update(provisioned)
    response = await client.post(
        "/config/sync",
        json={
            "container_id": "container-1",
            "generation": 12,
            "integration_id": "installed-uuid",
            "configs": [CONFIG, {"id": "config-2", "containerId": "container-1"}],
        },
    )
    assert response.status_code == 200 and response.json()["generation"] == 12
    source.pages.extend([_page(str(n), [10 + n], start=n) for n in range(1, 6)])
    headers = {"X-PiPhi-Idempotency-Key": "keep-private"}
    payload = {"command": "refresh", "config_id": "config-1", "params": {}}

    async def command(**extra):
        return await client.post("/command", headers=headers, json={**payload, **extra})

    assert (await command()).json()["config_id"] == "config-1"
    assert (await command()).json()["replayed"]
    assert (await command(config_id="config-2")).json()["config_id"] == "config-2"
    assert (await command(target={"configId": "config-2"})).status_code >= 400
    assert (await command(idempotency_key="another")).status_code >= 400
    assert (await command(params={"power": True})).status_code >= 400
    changed = await command(capability="device.refresh")
    assert changed.status_code == 409
    assert source.cursors == [None, None]
    assert (
        await client.post("/deconfigure/config-1", json={"configId": "other"})
    ).status_code >= 400
    assert (await client.post("/deconfigure/config-1")).status_code == 200
    assert (await command()).status_code == 404
    assert (await client.post("/config", json=CONFIG)).status_code == 200
    assert not (await command()).json()["replayed"]
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "other")
    client.headers["X-Container-Id"] = "other"
    assert (await client.get("/state")).status_code == 503
    with pytest.raises(HTTPException, match="identity"):
        await state.refresh_config("config-1")


async def test_inflight_binding_cannot_survive_teardown(runtime, provisioned, monkeypatch):
    client, source, _ = runtime

    async def teardown(**kwargs):
        await lifecycle._reset()
        return source.bindings

    monkeypatch.setattr(source, "list_bindings", teardown)
    response = await client.post("/config", headers=provisioned, json=CONFIG)
    assert response.status_code == 409
    assert not state.registry.ids() and not source.deliveries


@pytest.mark.parametrize("path", ["/deconfigure", "/deconfigure/config-1"])
async def test_deconfigure_checks_config_envelope_only(runtime, provisioned, path):
    client, _, _ = runtime
    client.headers.update(provisioned)
    await client.post("/config", json=CONFIG)
    body = {"config_id": "config-1", "config": {**CONFIG, "id": "other"}}
    assert (await client.post(path, json=body)).status_code == 422
    assert state.registry.ids() == ["config-1"]
    body["config"] = {**CONFIG, "children": [{"id": "provider-id"}]}
    assert (await client.post(path, json=body)).status_code == 200
    assert not state.registry.ids()


@pytest.mark.parametrize("first", [1, 2])
async def test_whole_snapshot_serializes_binding_and_generation(runtime, monkeypatch, first):
    _, source, calls = runtime
    entered, release = asyncio.Event(), asyncio.Event()
    original = source.list_bindings

    async def held(**kwargs):
        if not entered.is_set():
            entered.set()
            await release.wait()
        return await original(**kwargs)

    def snapshot(generation):
        return ScopedSnapshot(
            container_id="container-1",
            generation=generation,
            configs=[{"id": f"config-{generation}"}],
        )

    monkeypatch.setattr(source, "list_bindings", held)
    async with asyncio.timeout(5):
        slow = asyncio.create_task(sync_config(snapshot(first)))
        await entered.wait()
        competing = asyncio.create_task(sync_config(snapshot(3 - first)))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(slow, competing)
    assert state.runtime.process_state.current_generation == 2
    assert state.registry.ids() == ["config-2"]
    if first == 2:
        assert calls == ["config-2"]


async def test_core_dashboard_trace_is_incidental_but_nested_identity_is_not(runtime, provisioned):
    client, source, _ = runtime
    client.headers.update(provisioned)
    await client.post("/config", json={**CONFIG, "device_id": "device"})
    source.pages.append(_page("one", [12], start=1))

    async def post(trace, **extra):
        return await client.post(
            "/command",
            headers={
                "X-PiPhi-Command-Id": trace,
                "X-PiPhi-Correlation-Id": trace,
                "X-PiPhi-Idempotency-Key": "stable",
            },
            json={
                "command": "refresh",
                "args": {},
                "device_id": "device",
                "entity_id": None,
                "command_id": trace,
                "correlation_id": trace,
                "idempotency_key": "stable",
                "target": {"config_id": "config-1", "device_id": "device"},
                **extra,
            },
        )

    first = "87c264fa-d719-4623-aec9-4a2d53b47f03"
    second = "59082739-28e3-4c5f-98ae-c87b440f5e47"
    assert (await post(first)).json()["ok"]
    assert (await post(second)).json()["replayed"]
    assert (await post(second, correlation_id=first)).status_code >= 400
    assert (await post(second, automation_action={"dispatch_id": second})).status_code == 409
    assert (
        await post(second, target={"config_id": "config-1", "target_index": 1})
    ).status_code == 409
    assert source.cursors == [None]


@pytest.mark.parametrize("direct", [True, False])
async def test_cold_deletion_requires_durable_owner(runtime, provisioned, monkeypatch, direct):
    client, _, _ = runtime
    client.headers.update(provisioned)
    assert (await client.post("/config", json=CONFIG)).status_code == 200
    saved = state.store
    await lifecycle._reset()

    async def remove():
        if direct:
            return await client.post("/deconfigure/config-1")
        return await client.post(
            "/config/sync",
            json={
                "container_id": client.headers["X-Container-Id"],
                "configs": [],
                "deleted_config_ids": ["config-1"],
                "generation": 4,
            },
        )

    monkeypatch.setenv("PIPHI_CONTAINER_ID", "other")
    client.headers["X-Container-Id"] = "other"
    assert (await remove()).status_code == 409
    assert saved.load("config-1") is not None
    await lifecycle._reset()
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "container-1")
    client.headers.update(provisioned)
    assert (await remove()).status_code == 200
    assert saved.load("config-1") is None


async def test_command_selector_aliases_and_core_profile(runtime, provisioned):
    client, source, _ = runtime
    client.headers.update(provisioned)
    assert (
        await client.post("/config", json={**CONFIG, "device_id": "installed-device"})
    ).status_code == 200
    source.pages.append(_page("sample", [28], start=6))
    command = {
        "command": "refresh",
        "device_id": "installed-device",
        "args": {},
        "target": {"config_id": "config-1", "device_id": "installed-device"},
    }
    for extra in [
        {"capabilityId": "set_power"},
        {"target": {"config_id": "config-1", "deviceId": "wrong"}},
        {"metadata": {"device_id": "wrong"}},
        {"commandName": "switch"},
    ]:
        response = await client.post("/command", json={**command, **extra})
        assert response.status_code >= 400 and not source.cursors
    assert (await client.post("/command", json=command)).json()["ok"]


async def test_startup_checks_core_raw_rows_and_teardown(
    runtime, provisioned, monkeypatch, tmp_path
):
    _, source, calls = runtime
    path = tmp_path / "mount.json"
    path.write_text(json.dumps({"container_id": "other", "configs": [{"id": "mount"}]}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    rows = [
        {
            "config_id": "config-1",
            "config_data": CONFIG,
            "runtime_delivery": {"desired_generation": 5},
        },
        {
            "config_id": "config-2",
            "config_data": {"id": "config-2", "nested": {"containerId": "other"}},
        },
    ]
    requests = []

    def core(request):
        requests.append(request)
        return httpx.Response(200, json=rows)

    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        await lifecycle.startup_sync(state.runtime, client)
        assert len(requests) == 1 and not calls and not source.deliveries
        assert requests[0].headers["X-PiPhi-Integration-Token"] == "offline-fixture"
        rows.pop()
        await lifecycle.startup_sync(state.runtime, client)
        assert calls == ["config-1"] and state.runtime.process_state.current_generation == 5
        monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
        async with lifecycle.lifespan(app):
            assert not state.registry.ids()
        assert len(requests) == 2 and not state.runtime.auth.internal_token
        assert not state.runtime_data.configs and not state.registry.recent_events
        assert state.runtime.process_state.current_generation is None
