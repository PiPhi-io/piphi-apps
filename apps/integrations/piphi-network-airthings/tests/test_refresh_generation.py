from __future__ import annotations

import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

import piphi_network_airthings.runtime as runtime
from piphi_network_airthings.cloud.client import (
    AirthingsCloudDeviceRemovedError,
    AirthingsCloudRequestError,
)
from piphi_network_airthings.cloud.models import AirthingsLatestSample


@pytest.fixture
def refresh_device(fake_cloud_client, monkeypatch):
    config = {
        "id": "cfg-refresh",
        "container_id": "container-1",
        "client_id": "fixture-a",
        "client_secret": "fixture-placeholder",
        "account_id": "fixture-account",
        "serial_number": "fixture-serial",
    }
    serial = config["serial_number"]
    fake_cloud_client.devices[serial] = {
        "serialNumber": serial,
        "name": "Fixture",
        "type": "WAVE_MINI",
        "sensors": ["temp", "humidity"],
    }
    clock = SimpleNamespace(now="2026-11-16T12:00:00+00:00")
    monkeypatch.setattr(runtime, "_utc_now_iso", lambda: clock.now)
    return config, clock


@pytest.fixture
def offline_core(monkeypatch):
    async def send_metrics(**kwargs):
        pass

    async def send_event(**kwargs):
        return True

    monkeypatch.setattr(runtime, "telemetry_client", SimpleNamespace(send_metrics=send_metrics))
    monkeypatch.setattr(runtime, "event_client", SimpleNamespace(send_event=send_event))


def _sample(serial, minute, temperature):
    return AirthingsLatestSample(
        serial_number=serial,
        recorded_at=f"2026-11-16T11:{minute}:00+00:00",
        metrics={"temperature_c": temperature, "humidity_percent": 85.0},
        units={"temperature_c": "C", "humidity_percent": "%"},
    )


async def _drain_delivery(config_id):
    poll_task = runtime.poll_tasks.get(config_id)
    tasks = runtime.runtime.process_state.background_tasks
    await asyncio.gather(*(task for task in tasks if task is not poll_task))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "late_error", [None, AirthingsCloudRequestError, AirthingsCloudDeviceRemovedError],
)
@pytest.mark.parametrize("transition", ["rotate", "deconfigure"])
async def test_superseded_authenticated_refresh_is_discarded(
    async_client, fake_cloud_client, monkeypatch, refresh_device, late_error, transition,
):
    config, clock = refresh_device
    config_id = config["id"]
    refresh = {"command": "refresh", "entity_id": f"device:{config_id}"}
    started, release = asyncio.Event(), asyncio.Event()
    reads, telemetry, events = [], [], []

    async def send_metrics(**kwargs):
        telemetry.append(kwargs)

    async def send_event(**kwargs):
        events.append(kwargs)
        return True

    async def read(*, credentials, account_id, serial_number):
        assert account_id == config["account_id"]
        assert serial_number == config["serial_number"]
        reads.append(credentials.client_id)
        if reads == ["fixture-a"]:
            return _sample(serial_number, 55, 20.0)
        if credentials.client_id == "fixture-a":
            started.set()
            await release.wait()
            if late_error is not None:
                raise late_error("synthetic provider failure")
            # The old generation returns a newer observation than B.
            return _sample(serial_number, 58, 28.0)
        if reads.count("fixture-b") == 2:
            return _sample(serial_number, 59, 24.0)
        return _sample(serial_number, 57, 23.0)

    monkeypatch.setattr(fake_cloud_client, "latest_sample", read)
    monkeypatch.setattr(runtime, "telemetry_client", SimpleNamespace(send_metrics=send_metrics))
    monkeypatch.setattr(runtime, "event_client", SimpleNamespace(send_event=send_event))
    assert (await async_client.post("/config", json=config)).status_code == 200
    await _drain_delivery(config_id)

    pending = asyncio.create_task(async_client.post("/command", json=refresh))
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        clock.now = "2026-11-16T12:01:00+00:00"
        if transition == "rotate":
            rotated = await async_client.post("/config", json={**config, "client_id": "fixture-b"})
            assert rotated.status_code == 200
            state = runtime.registry.state_snapshots[config_id]["state"]
            assert state["sampled_at"] == "2026-11-16T11:57:00+00:00"
            assert state["source_observed_at"] == state["sampled_at"]
            assert state["fetched_at"] == clock.now
            assert runtime.poll_status[config_id]["last_poll_attempted_at"] == clock.now
            assert runtime.registry.get(config_id)["poll_health"] == "online"
        else:
            removed = await async_client.post("/deconfigure", json={"config": {"id": config_id}})
            assert removed.status_code == 200
            assert runtime.registry.get(config_id) is None
            assert config_id not in runtime.registry.state_snapshots
            assert config_id not in runtime.poll_status
        await _drain_delivery(config_id)
        expected = deepcopy((
            runtime.registry.state_snapshots, runtime.poll_status,
            runtime.registry.entries, runtime.registry.recent_events,
        ))
        telemetry.clear()
        events.clear()

        clock.now = "2026-11-16T12:02:00+00:00"
        release.set()
        response = await asyncio.wait_for(pending, timeout=3)
        await _drain_delivery(config_id)
        assert (
            runtime.registry.state_snapshots, runtime.poll_status,
            runtime.registry.entries, runtime.registry.recent_events,
        ) == expected
        assert telemetry == events == []
        assert response.status_code == 409
        assert reads == ["fixture-a", "fixture-a"] + (["fixture-b"] if transition == "rotate" else [])

        if transition == "rotate":
            response = await async_client.post("/command", json=refresh)
            await _drain_delivery(config_id)
            assert response.status_code == 200
            state = response.json()["state"]
            assert state["sampled_at"] == state["source_observed_at"] == "2026-11-16T11:59:00+00:00"
            assert state["fetched_at"] == clock.now
            assert state["temperature_c"] == 24.0
            assert [delivery["timestamp"] for delivery in telemetry] == [
                state["sampled_at"], clock.now,
            ]
            assert [event["event_type"] for event in events] == ["device.state_changed"]
            assert reads == ["fixture-a", "fixture-a", "fixture-b", "fixture-b"]
    finally:
        release.set()
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_rotation_waits_for_current_publication_and_keeps_fetch_time(
    async_client, fake_cloud_client, monkeypatch, refresh_device,
):
    config, clock = refresh_device
    config_id = config["id"]
    publishing, allow_publication, rotation_fetched = (
        asyncio.Event(), asyncio.Event(), asyncio.Event(),
    )
    reads, telemetry = [], []
    refresh_at = "2026-11-16T11:56:00+00:00"

    async def read(*, credentials, account_id, serial_number):
        reads.append(credentials.client_id)
        if credentials.client_id == "fixture-b":
            rotation_fetched.set()
            # Same observation: B must preserve successful measurement deduplication.
            return _sample(serial_number, 56, 21.0)
        if len(reads) == 1:
            return _sample(serial_number, 55, 20.0)
        return _sample(serial_number, 56, 21.0)

    async def send_metrics(*, timestamp, metrics, **kwargs):
        if timestamp == refresh_at:
            publishing.set()
            await allow_publication.wait()
            assert runtime.registry.get(config_id) is original_entry
        telemetry.append((timestamp, metrics))

    async def send_event(**kwargs):
        return True

    monkeypatch.setattr(fake_cloud_client, "latest_sample", read)
    monkeypatch.setattr(runtime, "telemetry_client", SimpleNamespace(send_metrics=send_metrics))
    monkeypatch.setattr(runtime, "event_client", SimpleNamespace(send_event=send_event))
    assert (await async_client.post("/config", json=config)).status_code == 200
    await _drain_delivery(config_id)
    original_entry = runtime.registry.get(config_id)
    response = await async_client.post(
        "/command", json={"command": "refresh", "entity_id": f"device:{config_id}"},
    )
    assert response.status_code == 200
    await asyncio.wait_for(publishing.wait(), timeout=3)

    clock.now = "2026-11-16T12:01:00+00:00"
    rotation = asyncio.create_task(
        async_client.post("/config", json={**config, "client_id": "fixture-b"}),
    )
    try:
        await asyncio.wait_for(rotation_fetched.wait(), timeout=3)
        assert runtime.registry.get(config_id) is original_entry
        clock.now = "2026-11-16T12:02:00+00:00"
    finally:
        allow_publication.set()
        await asyncio.wait_for(rotation, timeout=3)
        await _drain_delivery(config_id)

    assert rotation.result().status_code == 200
    assert runtime.registry.get(config_id) is not original_entry
    state = runtime.registry.state_snapshots[config_id]["state"]
    assert state["sampled_at"] == state["source_observed_at"] == refresh_at
    assert state["fetched_at"] == "2026-11-16T12:01:00+00:00"
    assert sum(timestamp == refresh_at for timestamp, _ in telemetry) == 1
    assert reads == ["fixture-a", "fixture-a", "fixture-b"]


@pytest.mark.asyncio
async def test_queued_refresh_delivery_checks_generation_at_send(
    async_client, fake_cloud_client, monkeypatch, refresh_device,
):
    config, clock = refresh_device
    config_id = config["id"]
    initial_sending, release, rotation_fetched = (
        asyncio.Event(), asyncio.Event(), asyncio.Event(),
    )
    initial = _sample(config["serial_number"], 55, 20.0)
    old_refresh = _sample(config["serial_number"], 57, 22.0)
    replacement = _sample(config["serial_number"], 58, 23.0)
    samples = iter([initial, replacement, old_refresh])
    telemetry, observed_events = [], []

    async def read(*, credentials, **kwargs):
        if credentials.client_id == "fixture-b":
            rotation_fetched.set()
        return next(samples)

    async def send_metrics(*, timestamp, **kwargs):
        if timestamp == initial.recorded_at:
            initial_sending.set()
            await release.wait()
        telemetry.append(timestamp)

    async def send_event(*, payload, **kwargs):
        if "source_observed_at" in payload:
            observed_events.append(payload["source_observed_at"])
        return True

    monkeypatch.setattr(fake_cloud_client, "latest_sample", read)
    monkeypatch.setattr(runtime, "telemetry_client", SimpleNamespace(send_metrics=send_metrics))
    monkeypatch.setattr(runtime, "event_client", SimpleNamespace(send_event=send_event))
    assert (await async_client.post("/config", json=config)).status_code == 200
    await asyncio.wait_for(initial_sending.wait(), timeout=3)
    clock.now = "2026-11-16T12:01:00+00:00"
    rotation = asyncio.create_task(
        async_client.post("/config", json={**config, "client_id": "fixture-b"}),
    )
    try:
        await asyncio.wait_for(rotation_fetched.wait(), timeout=3)
        clock.now = "2026-11-16T12:02:00+00:00"
        refresh = await async_client.post(
            "/command", json={"command": "refresh", "entity_id": f"device:{config_id}"},
        )
        assert refresh.status_code == 200
        assert refresh.json()["sampled_at"] == old_refresh.recorded_at
    finally:
        release.set()
        await asyncio.wait_for(rotation, timeout=3)
        await _drain_delivery(config_id)

    assert rotation.result().status_code == 200
    assert old_refresh.recorded_at not in telemetry
    assert "2026-11-16T12:02:00+00:00" not in telemetry
    assert replacement.recorded_at in telemetry
    assert observed_events == [replacement.recorded_at]


@pytest.mark.asyncio
@pytest.mark.parametrize("transition", ["rotate", "remove", "remove-absent", "replace-remove"])
@pytest.mark.parametrize("list_fails", [False, True])
async def test_delayed_config_discovery_cannot_apply_after_lifecycle_change(
    async_client, fake_cloud_client, monkeypatch, refresh_device, offline_core,
    transition, list_fails,
):
    config, _ = refresh_device
    config_id = config["id"]
    serial = config["serial_number"]
    fake_cloud_client.samples[serial] = {
        "data": {"recorded": "2026-11-16T11:55:00+00:00", "temp": 20.0},
    }
    if transition in {"rotate", "remove"}:
        assert (await async_client.post("/config", json=config)).status_code == 200
        await _drain_delivery(config_id)

    list_devices = fake_cloud_client.list_devices
    listing, release = asyncio.Event(), asyncio.Event()

    async def delayed_list(credentials, *, account_id):
        if credentials.client_id == "fixture-delayed":
            listing.set()
            await release.wait()
            if list_fails:
                raise AirthingsCloudRequestError("synthetic discovery failure")
        return await list_devices(credentials, account_id=account_id)

    monkeypatch.setattr(fake_cloud_client, "list_devices", delayed_list)
    delayed = asyncio.create_task(
        async_client.post("/config", json={**config, "client_id": "fixture-delayed"}),
    )
    try:
        await asyncio.wait_for(listing.wait(), timeout=3)
        if transition in {"rotate", "replace-remove"}:
            assert (await async_client.post(
                "/config", json={**config, "client_id": "fixture-b"},
            )).status_code == 200
        if transition != "rotate":
            assert (await async_client.post(
                "/deconfigure", json={"config": {"id": config_id}},
            )).status_code == 200
        await _drain_delivery(config_id)
        current = runtime.registry.get(config_id)
        snapshot = deepcopy(runtime.registry.state_snapshots)
        events = deepcopy(runtime.registry.recent_events)
        reads = list(fake_cloud_client.latest_sample_calls)

        release.set()
        response = await asyncio.wait_for(delayed, timeout=3)
        assert response.status_code == 409
        assert runtime.registry.get(config_id) is current
        assert runtime.registry.state_snapshots == snapshot
        assert runtime.registry.recent_events == events
        assert fake_cloud_client.latest_sample_calls == reads

        assert (await async_client.post(
            "/config", json={**config, "client_id": "fixture-current"},
        )).status_code == 200
        assert runtime.registry.get(config_id) is not current
        assert fake_cloud_client.latest_sample_calls == [*reads, serial]
    finally:
        release.set()
        if not delayed.done():
            delayed.cancel()
        await asyncio.gather(delayed, return_exceptions=True)
        await _drain_delivery(config_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("transition", ["rotate", "remove"])
async def test_refresh_key_replays_only_for_the_generation_that_recorded_it(
    async_client, fake_cloud_client, refresh_device, offline_core, transition,
):
    config, _ = refresh_device
    config_id = config["id"]
    serial = config["serial_number"]
    fake_cloud_client.samples[serial] = {
        "data": {"recorded": "2026-11-16T11:55:00+00:00", "temp": 20.0},
    }
    old_headers = {"X-PiPhi-Idempotency-Key": f"airthings-{transition}-old"}
    new_headers = {"X-PiPhi-Idempotency-Key": f"airthings-{transition}-new"}
    command = {"command": "refresh", "entity_id": f"device:{config_id}"}
    assert (await async_client.post("/config", json=config)).status_code == 200
    initial = await async_client.post("/command", json=command, headers=old_headers)
    assert initial.status_code == 200 and not initial.json()["replayed"]
    replay = await async_client.post("/command", json=command, headers=old_headers)
    assert replay.status_code == 200 and replay.json()["replayed"]
    assert fake_cloud_client.latest_sample_calls == [serial, serial]

    if transition == "remove":
        assert (await async_client.post(
            "/deconfigure", json={"config": {"id": config_id}},
        )).status_code == 200
        retired = await async_client.post("/command", json=command, headers=old_headers)
        assert retired.status_code == 404
        assert fake_cloud_client.latest_sample_calls == [serial, serial]
    fake_cloud_client.samples[serial]["data"].update(
        recorded="2026-11-16T11:58:00+00:00", temp=24.0,
    )
    assert (await async_client.post(
        "/config", json={**config, "client_id": "fixture-b"},
    )).status_code == 200
    stale = await async_client.post("/command", json=command, headers=old_headers)
    assert stale.status_code == 409
    assert fake_cloud_client.latest_sample_calls == [serial, serial, serial]

    current = await async_client.post("/command", json=command, headers=new_headers)
    assert current.status_code == 200 and not current.json()["replayed"]
    assert current.json()["state"]["temperature_c"] == 24.0
    assert fake_cloud_client.latest_sample_calls == [serial, serial, serial, serial]
    await _drain_delivery(config_id)


@pytest.mark.asyncio
async def test_removal_waits_for_inflight_publication(
    async_client, fake_cloud_client, monkeypatch, refresh_device, offline_core,
):
    config, _ = refresh_device
    config_id = config["id"]
    serial = config["serial_number"]
    fake_cloud_client.samples[serial] = {
        "data": {"recorded": "2026-11-16T11:55:00+00:00", "temp": 20.0},
    }
    publishing, release, removing = asyncio.Event(), asyncio.Event(), asyncio.Event()
    entry_at_delivery = []
    remove_config = runtime.remove_config

    async def block_measurement(*, metrics, **kwargs):
        if "temperature_c" in metrics:
            publishing.set()
            await release.wait()
            entry_at_delivery.append(runtime.registry.get(config_id))

    async def observe_removal(config_id):
        removing.set()
        return await remove_config(config_id)

    monkeypatch.setattr(runtime.telemetry_client, "send_metrics", block_measurement)
    monkeypatch.setattr(runtime, "remove_config", observe_removal)
    assert (await async_client.post("/config", json=config)).status_code == 200
    await asyncio.wait_for(publishing.wait(), timeout=3)
    original = runtime.registry.get(config_id)
    removal = asyncio.create_task(
        async_client.post("/deconfigure", json={"config": {"id": config_id}}),
    )
    try:
        await asyncio.wait_for(removing.wait(), timeout=3)
        assert not removal.done()
        assert runtime.registry.get(config_id) is original
    finally:
        release.set()
        await asyncio.wait_for(removal, timeout=3)
        await _drain_delivery(config_id)

    assert removal.result().status_code == 200
    assert len(entry_at_delivery) == 1 and entry_at_delivery[0] is original
    assert runtime.registry.get(config_id) is None
    assert config_id not in runtime.registry.state_snapshots
    assert config_id not in runtime.poll_status
    assert config_id not in runtime.poll_tasks


@pytest.mark.asyncio
async def test_keyed_refresh_cannot_switch_entries_during_ledger_lookup(
    async_client, fake_cloud_client, monkeypatch, refresh_device, offline_core,
):
    config, _ = refresh_device
    config_id = config["id"]
    serial = config["serial_number"]
    fake_cloud_client.samples[serial] = {
        "data": {"recorded": "2026-11-16T11:55:00+00:00", "temp": 20.0},
    }
    headers = {"X-PiPhi-Idempotency-Key": "airthings-delayed-lookup"}
    command = {"command": "refresh", "entity_id": f"device:{config_id}"}
    assert (await async_client.post("/config", json=config)).status_code == 200

    store = runtime.automation_registry.idempotency_store
    get_receipt = store.get
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed_lookup(key):
        started.set()
        await release.wait()
        return await get_receipt(key)

    monkeypatch.setattr(store, "get", delayed_lookup)
    refresh = asyncio.create_task(async_client.post("/command", json=command, headers=headers))
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        assert (await async_client.post(
            "/config", json={**config, "client_id": "fixture-b"},
        )).status_code == 200
        release.set()
        assert (await asyncio.wait_for(refresh, timeout=3)).status_code == 409
        assert fake_cloud_client.latest_sample_calls == [serial, serial]
        retry = await async_client.post("/command", json=command, headers=headers)
        assert retry.status_code == 200 and not retry.json()["replayed"]
        assert fake_cloud_client.latest_sample_calls == [serial, serial, serial]
    finally:
        release.set()
        if not refresh.done():
            refresh.cancel()
        await asyncio.gather(refresh, return_exceptions=True)
        await _drain_delivery(config_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("transition", ["none", "remove", "replace"])
async def test_cancelled_first_config_does_not_publish_or_remove_another_entry(
    async_client, fake_cloud_client, monkeypatch, refresh_device, offline_core, transition,
):
    config, _ = refresh_device
    config_id = config["id"]
    serial = config["serial_number"]
    reading = asyncio.Event()
    reads, deliveries = [], []
    sample = _sample(serial, 55, 21.0)

    async def read(*, credentials, **kwargs):
        reads.append(credentials.client_id)
        if len(reads) == 1:
            reading.set()
            await asyncio.Future()
        return sample

    async def send_metrics(**kwargs):
        deliveries.append(kwargs)

    monkeypatch.setattr(fake_cloud_client, "latest_sample", read)
    monkeypatch.setattr(runtime.telemetry_client, "send_metrics", send_metrics)
    pending = asyncio.create_task(async_client.post("/config", json=config))
    try:
        await asyncio.wait_for(reading.wait(), timeout=3)
        if transition == "remove":
            response = await async_client.post("/deconfigure", json={"config": {"id": config_id}})
            assert response.status_code == 200
            assert not any(
                event["event_type"] == "device.deconfigured"
                for event in runtime.registry.recent_events
            )
        if transition == "replace":
            response = await async_client.post("/config", json={**config, "client_id": "fixture-b"})
            assert response.status_code == 200
            await _drain_delivery(config_id)

        current = runtime.registry.get(config_id) if transition == "replace" else None
        current_poll = runtime.poll_tasks.get(config_id) if transition == "replace" else None
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, timeout=3)
        assert runtime.registry.get(config_id) is current
        assert runtime.poll_tasks.get(config_id) is current_poll
        if current is None:
            assert config_id not in runtime.registry.state_snapshots
            assert config_id not in runtime.poll_status
            assert runtime.runtime_secrets.get(config_id) is None
            assert not runtime.registry.recent_events
            assert not deliveries
        else:
            assert runtime.runtime_secrets.get(config_id).client_id.get_secret_value() == "fixture-b"
            assert not current["reconfigured"]
            assert current_poll is not None and not current_poll.done()

        # Retrying installation (or reapplying the winning entry) reads once
        # and sends exactly one measurement for the provider observation.
        retry_config = config if current is None else {**config, "client_id": "fixture-b"}
        assert (await async_client.post("/config", json=retry_config)).status_code == 200
        await _drain_delivery(config_id)
        assert reads == (
            ["fixture-a", "fixture-b", "fixture-b"] if current else ["fixture-a", "fixture-a"]
        )
        measurements = [delivery for delivery in deliveries if "temperature_c" in delivery["metrics"]]
        assert [delivery["timestamp"] for delivery in measurements] == [sample.recorded_at]
        assert runtime.registry.state_snapshots[config_id]["state"]["sampled_at"] == sample.recorded_at
        assert not runtime.poll_tasks[config_id].done()
    finally:
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
        await _drain_delivery(config_id)
