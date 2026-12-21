import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import HTTPException
from piphi_runtime_kit_python import schedule_telemetry_delivery

from piphi_network_weatherxm import lifecycle, state
from piphi_network_weatherxm.main import app
from piphi_network_weatherxm.schemas import DeviceConfig
from piphi_network_weatherxm.weatherxm import WeatherXMError, WeatherXMReading

pytestmark = pytest.mark.anyio
INSTALL = "00000000-0000-4000-8000-000000000123"
CONFIG = {"id": "roof", "configId": "roof", "station_id": "wx-roof", "device_id": "sensor",
          "api_token": "synthetic-secret"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


def row(config=CONFIG, generation=17):
    identity = {"config_id": config["id"], "integration_id": INSTALL, "container_id": "worker-a"}
    return {"config_data": {**identity, **config}, **identity, "active": True,
            "runtime_delivery": {"desired_generation": generation, "status": "pending",
                                 "message": "Configuration is saved in Core."}}


async def restore(rows, status=200):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(status, json=rows)
    )) as client:
        await lifecycle.startup_sync(state.runtime, client)


@pytest.fixture
async def rig(monkeypatch, core_headers):
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALL)
    monkeypatch.setenv("PIPHI_CORE_BASE_URL", "http://core.test/")
    monkeypatch.setattr(state.registry, "entries", {})
    monkeypatch.setattr(state.registry, "state_snapshots", {})
    monkeypatch.setattr(state.runtime.process_state, "current_generation", None)
    monkeypatch.setattr(state, "_clients", {})
    monkeypatch.setattr(state, "_poll_tasks", {})
    clients = []

    class Synthetic:
        def __init__(self, *, api_token, **kwargs):
            self.token = api_token.get_secret_value()
            self.closed = 0
            clients.append(self)

        async def latest_reading(self, station_id):
            if self.token == "bad":
                raise WeatherXMError("auth")
            observed = datetime.now(UTC) - timedelta(minutes=2)
            return WeatherXMReading({"temperature_c": 20}, {"temperature_c": "C"}, {},
                                    observed.isoformat(), 2, {"id": station_id}, observed)

        async def close(self):
            self.closed += 1

    monkeypatch.setattr(state, "WeatherXMClient", Synthetic)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://runtime", headers=core_headers) as peer:
            yield clients, peer
    finally:
        await state.shutdown()


async def test_restart_uses_only_authenticated_core_and_installed_identity(
    rig, tmp_path, monkeypatch, isolated_delivery
):
    clients, peer = rig
    cache = tmp_path / "configs.json"
    cache.write_text(json.dumps({"container_id": "worker-a", "generation": 900,
                                 "configs": [{"id": "cached", "station_id": "cached"}]}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(cache))
    calls = []

    def core(request):
        calls.append(request)
        return httpx.Response(200, json=[row()])

    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        await lifecycle.startup_sync(state.runtime, client)
    assert len(calls) == 1
    assert str(calls[0].url) == (
        "http://core.test/api/v2/integrations/config/fetch/all/by/container/internal?container_id=worker-a"
    )
    assert calls[0].headers["X-Container-Id"] == "worker-a"
    assert calls[0].headers["X-PiPhi-Integration-Token"] == "test-only-token"
    assert state.registry.ids() == ["roof"] and state._clients["roof"] is clients[0]
    assert not state._poll_tasks["roof"].done()
    assert state.registry.get("roof")["integration_id"] == INSTALL
    assert state.registry.get("roof")["latest_state"]["temperature_c"] == 20
    assert len(isolated_delivery) == 2 and all(d["container_id"] == "worker-a" for d in isolated_delivery)
    reply = await peer.post("/config/sync", json={"container_id": "worker-a", "generation": 16, "configs": []})
    assert reply.json()["status"] == "stale_ignored"
    assert state.registry.ids() == ["roof"]


async def test_unavailable_invalid_or_partial_inventory_never_means_empty(rig, caplog):
    clients, _ = rig
    await state.apply_config(DeviceConfig(**CONFIG))
    owner, task = state.registry.get("roof"), state._poll_tasks["roof"]
    sibling = {"id": "second", "station_id": "second", "api_token": "synthetic-secret"}
    for status in (204, 301, 401, 403, 409, 503):
        await restore([], status)
    for broken in (
        {}, {"config_data": None}, row() | {"active": False}, row() | {"configId": "other"},
        row() | {"integrationId": "foreign"}, row() | {"container_id": "foreign"},
        row() | {"nested": [{"containerId": "foreign"}]}, row(CONFIG, 19),
        row(CONFIG, True), row(CONFIG, "17"), row(CONFIG, -1),
        row(CONFIG | {"config_id": "other"}), row(CONFIG | {"deviceId": "other"}),
        row(CONFIG | {"stationId": "other"}), row(CONFIG | {"base_url": "http://localhost"}),
        row(CONFIG | {"integration_id": "other"}), row(CONFIG | {"station_id": "second"}),
        row(sibling), row(CONFIG | {"station_id": "different"}),
    ):
        await restore([row(sibling), broken])
        assert state.registry.get("roof") is owner and state._poll_tasks["roof"] is task
        assert len(clients) == 1 and not clients[0].closed
    assert "synthetic-secret" not in caplog.text
    await restore([])
    assert not state.registry.ids() and clients[0].closed == 1 and task.done()


@pytest.mark.parametrize("stage", ["fetch", "probe"])
@pytest.mark.parametrize("operation", ["remove", "replace", "rotate"])
async def test_old_startup_never_overwrites_new_intent(rig, monkeypatch, stage, operation):
    clients, _ = rig
    entered, resume = asyncio.Event(), asyncio.Event()
    original = state.WeatherXMClient.latest_reading

    async def provider(self, station):
        if stage == "probe" and self.token == "synthetic-secret":
            entered.set()
            await resume.wait()
        return await original(self, station)

    async def core(_):
        if stage == "fetch":
            entered.set()
            await resume.wait()
        return httpx.Response(200, json=[row()])

    monkeypatch.setattr(state.WeatherXMClient, "latest_reading", provider)
    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        work = asyncio.create_task(lifecycle.startup_sync(state.runtime, client))
        await asyncio.sleep(0)
        assert entered.is_set()
        if operation == "replace":
            await state.apply_config(DeviceConfig(**(CONFIG | {"api_token": "new"})))
        elif operation == "remove":
            await state.remove_config("roof")
        else:
            monkeypatch.setenv("PIPHI_INTEGRATION_ID", "00000000-0000-4000-8000-000000000456")
        resume.set()
        await work
    assert state.config_sync.get_current_generation() is None
    assert state.registry.ids() == (["roof"] if operation == "replace" else [])
    assert all(c.closed == 1 for c in clients if c.token != "new")
    if operation == "replace":
        assert state._clients["roof"].token == "new"


async def test_provider_rejection_preserves_working_inventory_and_closes_staged_clients(rig):
    clients, _ = rig
    await state.apply_config(DeviceConfig(**CONFIG))
    owner = state.registry.get("roof")
    await restore([row({"id": "a", "station_id": "a", "api_token": "good"}),
                   row({"id": "b", "station_id": "b", "api_token": "bad"})])
    assert state.registry.ids() == ["roof"] and state.registry.get("roof") is owner
    assert [c.closed for c in clients] == [0, 1, 1]
    assert state.config_sync.get_current_generation() is None


async def test_remove_cannot_delete_new_owner_after_slow_close(rig, monkeypatch):
    clients, _ = rig
    await state.apply_config(DeviceConfig(**CONFIG))
    entered, resume = asyncio.Event(), asyncio.Event()

    async def close():
        entered.set()
        await resume.wait()

    monkeypatch.setattr(clients[0], "close", close)
    removing = asyncio.create_task(state.remove_config("roof"))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await asyncio.wait_for(state.apply_config(DeviceConfig(**(CONFIG | {"api_token": "new"}))), 2)
    finally:
        resume.set()
    assert await removing
    assert state.registry.get("roof")["latest_state"]["available"]
    assert state._clients["roof"].token == "new"


@pytest.mark.parametrize("path", ["/deconfigure", "/deconfigure/roof"])
async def test_dual_core_selectors_are_exact_and_never_coerced(rig, path):
    clients, peer = rig
    await state.apply_config(DeviceConfig(**CONFIG))
    ids = dict.fromkeys(("id", "configId", "config_id"), "roof")
    for alias in ids:
        for bad in (None, False, 1, {}, [], " roof", "roof ", "ROOF", "other", ""):
            for nested in (True, False):
                body = {**ids, "config": ids.copy()}
                (body["config"] if nested else body)[alias] = bad
                assert (await peer.post(path, json=body)).status_code == 422
    for raw in ('{"config_id":"bad","config_id":"roof"}', '{"config_id":"roof","config":null}',
                '{"config_id":"roof","config":{"id":"bad","id":"roof"}}'):
        assert (await peer.post(path, content=raw, headers={"Content-Type": "application/json"})).status_code == 422
    assert state.registry.ids() == ["roof"] and clients[0].closed == 0
    matching = {**ids, "config": {**ids, "provider": {"id": "different"}}}
    assert (await peer.post(path, json=matching)).json()["removed"]
    assert clients[0].closed == 1


async def test_live_snapshot_supersedes_blocked_startup_without_stale_delivery(
    rig, monkeypatch, isolated_delivery
):
    clients, peer = rig
    entered, release = asyncio.Event(), asyncio.Event()
    original = state.WeatherXMClient.latest_reading

    async def probe(self, station):
        if self.token == "synthetic-secret":
            entered.set()
            await release.wait()
        return await original(self, station)

    monkeypatch.setattr(state.WeatherXMClient, "latest_reading", probe)
    old = asyncio.create_task(restore([row()]))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        response = await asyncio.wait_for(peer.post("/config/sync", json={
            "containerId": "worker-a", "integrationId": INSTALL, "generation": 18,
            "configs": [CONFIG | {"api_token": "new"}],
        }), 2)
        assert response.json()["status"] == "synced"
    finally:
        release.set()
        await old
    assert len(isolated_delivery) == 2
    assert clients[0].closed == 1 and state._clients["roof"].token == "new"
    assert state.config_sync.get_current_generation() == 18


async def test_missing_auth_offline_and_duplicate_wire_keys_preserve_owner(rig, monkeypatch, caplog):
    clients, _ = rig
    await state.apply_config(DeviceConfig(**CONFIG))
    owner = state.registry.get("roof")
    requests = []

    def core(request):
        requests.append(request)
        raise httpx.ConnectError("synthetic-secret")

    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        for name in ("PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"):
            with monkeypatch.context() as missing:
                missing.delenv(name)
                await lifecycle.startup_sync(state.runtime, client)
        assert not requests
        await lifecycle.startup_sync(state.runtime, client)
        assert len(requests) == 1
    for bad in (b'{"id":"other","id":"roof","station_id":"wx-roof"}',
                b'{"containerId":"foreign","containerId":"worker-a","id":"roof","station_id":"wx-roof"}'):
        wire = b'[{"config_data":' + bad + b'}]'
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=wire)
        )) as client:
            await lifecycle.startup_sync(state.runtime, client)
    assert state.registry.get("roof") is owner and clients[0].closed == 0
    assert "synthetic-secret" not in caplog.text


@pytest.mark.parametrize("cancel", [True, False])
async def test_inflight_reconfigure_cannot_reclaim_removed_poll_or_state(rig, monkeypatch, cancel):
    clients, _ = rig
    await state.apply_config(DeviceConfig(**CONFIG))
    old = state.registry.get("roof")
    entered, release = asyncio.Event(), asyncio.Event()
    original = state.WeatherXMClient.latest_reading

    async def delayed(self, station):
        entered.set()
        await release.wait()
        return await original(self, station)

    monkeypatch.setattr(state.WeatherXMClient, "latest_reading", delayed)
    pending = asyncio.create_task(state.apply_config(DeviceConfig(**CONFIG)))
    await asyncio.wait_for(entered.wait(), 2)
    await state.remove_config("roof")
    if cancel:
        pending.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError if cancel else HTTPException):
        await pending
    await state.refresh_entry(old)
    assert not state.registry.ids() and not state.registry.state_snapshots
    assert not state._clients and not state._poll_tasks
    assert [c.closed for c in clients] == [1, 1]


async def test_lifespan_owns_one_core_transport_and_drains_all_restored_pollers(rig, monkeypatch):
    clients, _ = rig
    rows = [row({"id": f"c{i}", "station_id": f"station-{i}", "api_token": "synthetic"})
            for i in range(64)]
    requests = []

    def core(request):
        requests.append(request)
        return httpx.Response(200, json=rows)

    def factory(**options):
        assert options["trust_env"] is False and options["follow_redirects"] is False
        return httpx.AsyncClient(transport=httpx.MockTransport(core), **options)

    monkeypatch.setattr(lifecycle, "AsyncClient", factory)
    async with lifecycle.lifespan(app):
        assert len(requests) == 1 and len(clients) == 64
        tasks = list(state._poll_tasks.values())
        assert len(tasks) == 64 and all(not task.done() for task in tasks)
        transport = state.runtime.process_state.core_http_client
        assert transport is not None and not transport.is_closed
    assert transport.is_closed and state.runtime.process_state.core_http_client is None
    assert all(t.done() for t in tasks) and not state._poll_tasks
    assert all(c.closed == 1 for c in clients)


async def test_authoritative_empty_is_not_authority_over_a_different_installation(rig, monkeypatch):
    clients, _ = rig
    await restore([row()])
    owner = state.registry.get("roof")
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", "00000000-0000-4000-8000-000000000456")
    await restore([])
    assert state.registry.get("roof") is owner and clients[0].closed == 0


async def test_fresh_poll_during_replacement_keeps_its_observation_watermark(rig, monkeypatch):
    clients, _ = rig
    await restore([row()])
    entered, resume = asyncio.Event(), asyncio.Event()
    now = datetime.now(UTC)

    async def probe(self, station):
        replacing = self is not clients[0]
        if replacing:
            entered.set()
            await resume.wait()
        observed = now - timedelta(seconds=60 if replacing else 1)
        return WeatherXMReading({"temperature_c": 1 if replacing else 22}, {"temperature_c": "C"}, {},
                                observed.isoformat(), 1, {"id": station}, observed)

    monkeypatch.setattr(state.WeatherXMClient, "latest_reading", probe)
    work = asyncio.create_task(restore([row(generation=18)]))
    await asyncio.wait_for(entered.wait(), 2)
    good = await state.refresh_entry(state.registry.get("roof"))
    resume.set()
    await work
    latest = state.registry.get("roof")["latest_state"]
    assert latest["temperature_c"] == 22 and latest["last_success_at"] == good["last_success_at"]
    assert latest["source_observed_at"] == good["source_observed_at"]
    assert latest["error_class"] == "observation_regressed"


async def test_scope_and_duplicate_keys_checked_before_any_http_effect(rig):
    clients, peer = rig
    await state.apply_config(DeviceConfig(**CONFIG))
    for path in ("/deconfigure", "/deconfigure/roof"):
        for data in ({"integrationId": "foreign"}, {"container_id": "other"},
                     {"config": {"child": [{"integration_id": "foreign"}]}}):
            result = await peer.post(path, json={"config_id": "roof", **data})
            assert result.status_code == 403
        assert (await peer.post(path + "?containerId=foreign", json={"config_id": "roof"})).status_code == 403
    for body in ({}, {"id": "roof"}, {"config": {"id": "roof"}}):
        response = await peer.post("/deconfigure", json=body)
        assert response.json() == {"ok": False, "reason": "missing config_id"}
    for raw in (b"null", b"[]", b"{", b'{"id":"bad","id":"roof"}'):
        assert (await peer.post("/deconfigure/roof", content=raw)).status_code == 422
    assert clients[0].closed == 0
    assert (await peer.post("/deconfigure/roof")).json()["removed"] is True
    assert (await peer.post("/deconfigure/roof")).json()["removed"] is False
    assert clients[0].closed == 1


async def test_incomplete_core_rows_never_authorize_omissions_or_probes(rig, isolated_delivery):
    clients, _ = rig
    await state.apply_config(DeviceConfig(**CONFIG))
    owner = state.registry.get("roof")
    original = state._poll_tasks["roof"]
    isolated_delivery.clear()
    other = {"id": "sibling", "station_id": "yard", "api_token": "synthetic"}
    for nested, fields in (
        (False, ("config_id", "container_id", "integration_id", "active", "runtime_delivery")),
        (True, ("id", "config_id", "container_id", "integration_id")),
    ):
        for field in fields:
            broken = row(other)
            del (broken["config_data"] if nested else broken)[field]
            await restore([broken])
            assert state.registry.get("roof") is owner, (nested, field)
            assert state._poll_tasks["roof"] is original and not original.done()
            assert not isolated_delivery and len(clients) == 1
            assert state.config_sync.get_current_generation() is None


@pytest.mark.parametrize("explicit_null", [False, True])
async def test_credible_legacy_generation_only_on_cold_restore(rig, explicit_null):
    clients, _ = rig
    legacy = row(generation=None)
    if not explicit_null:
        del legacy["runtime_delivery"]["desired_generation"]
    for bad in ({}, None, {"status": "pending"}, {"message": "x"}, {"status": "failed", "message": " "},
                *(legacy["runtime_delivery"] | {key: value} for key, value in (
                    ("applied_generation", 1), ("runtime_reported_generation", 0),
                    ("desired_config_hash", "sha"), ("requires_runtime_ack", True), ("status", "applied")
                ))):
        await restore([legacy | {"runtime_delivery": bad}])
        assert not clients, bad
    await restore([legacy])
    assert len(clients) == 1 and state.config_sync.get_current_generation() is None
    await restore([row()])
    owner = state.registry.get("roof")
    await restore([legacy])
    assert state.registry.get("roof") is owner and len(clients) == 2
    assert state.config_sync.get_current_generation() == 17
    await restore([])
    assert not state.registry.ids()


@pytest.mark.parametrize("failure", ["state", "event", "finalize", "cancel", "schedule"])
@pytest.mark.parametrize("omitted", [False, True])
async def test_failed_batch_keeps_live_inventory_and_never_dispatches(
    rig, monkeypatch, failure, omitted, isolated_delivery
):
    clients, _ = rig
    await restore([row(generation=6)])
    owner = state.registry.get("roof")
    original_task = state._poll_tasks["roof"]
    original_state = state.registry.state_snapshots["roof"]
    original_events = list(state.registry.recent_events)
    isolated_delivery.clear()
    later = {"id": "later", "station_id": "second", "api_token": "other"}
    first = {"id": "first", "station_id": "first", "api_token": "new"} if omitted else CONFIG
    rows = [row(first), row(later)]
    dispatched = []
    scheduled = []

    async def send(key):
        dispatched.append(key)

    def schedule(**kwargs):
        if failure == "schedule" and kwargs["config_id"] == "later":
            raise RuntimeError("scheduling failed")
        scheduled.append(kwargs["config_id"])
        return asyncio.create_task(send(kwargs["config_id"]))

    monkeypatch.setattr(state, "schedule_telemetry_delivery", schedule)
    if failure in ("state", "cancel"):
        update = type(state.registry).update_state

        def fail_update(self, key, *args, **kwargs):
            result = update(self, key, *args, **kwargs)
            if key == "later":
                raise asyncio.CancelledError if failure == "cancel" else RuntimeError("later state failed")
            return result

        monkeypatch.setattr(type(state.registry), "update_state", fail_update)
    if failure == "event":
        append = type(state.registry).append_event

        def fail_event(self, event):
            result = append(self, event)
            if event.get("config_id") == "later":
                raise RuntimeError("later event failed")
            return result

        monkeypatch.setattr(type(state.registry), "append_event", fail_event)
    if failure == "finalize":
        apply = type(state.config_sync).apply_snapshot

        async def fail_finalize(self, **kwargs):
            await apply(self, **kwargs)
            raise RuntimeError("response finalization failed")

        monkeypatch.setattr(type(state.config_sync), "apply_snapshot", fail_finalize)
    if failure == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await restore(rows)
    else:
        await restore(rows)
    await asyncio.sleep(0)
    assert not dispatched
    if failure != "schedule":
        assert not scheduled
    assert state.registry.ids() == ["roof"] and state.registry.get("roof") is owner
    assert state.registry.state_snapshots == {"roof": original_state}
    assert state.registry.recent_events == original_events
    assert state._clients == {"roof": clients[0]}
    assert state._poll_tasks == {"roof": original_task} and not original_task.done()
    assert [c.closed for c in clients] == [0, 1, 1]
    assert state.config_sync.get_current_generation() == 6


async def test_real_tracked_scheduler_cannot_send_before_every_station_is_ready(rig, monkeypatch):
    clients, _ = rig
    await restore([row(generation=6)])
    owner = state.registry.get("roof")
    original_task = state._poll_tasks["roof"]
    sent = []
    work = []
    rows = [row({"id": str(i), "station_id": f"wx-{i}", "api_token": "synthetic"}) for i in range(32)]

    class LocalCore:
        async def send_metrics(self, **kwargs):
            sent.append((kwargs["config_id"], len(state.registry.ids()), state.config_sync.get_current_generation()))

    def tracked(**kwargs):
        task = schedule_telemetry_delivery(**kwargs)
        work.append(task)
        return task

    monkeypatch.setattr(state, "telemetry", LocalCore())
    monkeypatch.setattr(state, "schedule_telemetry_delivery", tracked)
    with monkeypatch.context() as limit:
        limit.setattr(state.runtime.process_state, "max_background_tasks", 63)
        await restore(rows)
    await asyncio.gather(*work, return_exceptions=True)
    assert not sent and state.registry.get("roof") is owner
    assert state.config_sync.get_current_generation() == 6
    assert state._poll_tasks == {"roof": original_task} and not original_task.done()
    assert clients[0].closed == 0 and all(c.closed == 1 for c in clients[1:])
    work.clear()
    await restore(rows)
    assert all(await asyncio.gather(*work))
    assert sorted(sent) == sorted((str(i), 32, 17) for i in range(32) for _ in range(2))
    assert original_task.done() and clients[0].closed == 1


async def test_live_failure_never_returns_synced_or_advances_generation(rig, monkeypatch, isolated_delivery):
    clients, peer = rig
    await restore([row(generation=6)])
    isolated_delivery.clear()
    owner = state.registry.get("roof")
    update = type(state.registry).update_state

    def fail(self, key, *args, **kwargs):
        if key == "last":
            raise RuntimeError("synthetic-secret")
        return update(self, key, *args, **kwargs)

    monkeypatch.setattr(type(state.registry), "update_state", fail)
    response = await peer.post("/config/sync", json={
        "container_id": "worker-a", "generation": 7,
        "configs": [{"id": key, "station_id": key, "api_token": "synthetic"} for key in ("first", "last")],
    })
    assert response.status_code == 503 and "synthetic-secret" not in response.text
    assert not isolated_delivery and state.registry.get("roof") is owner
    assert state.config_sync.get_current_generation() == 6 and clients[0].closed == 0
    downgrade = await peer.post("/config/sync", json={"container_id": "worker-a", "configs": []})
    assert downgrade.status_code == 409 and state.registry.get("roof") is owner
