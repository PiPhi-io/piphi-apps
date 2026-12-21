import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import HTTPException

from piphi_network_weatherxm import state
from piphi_network_weatherxm.schemas import DeviceConfig


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def station(monkeypatch):
    # Use raw wire data: encoding through httpx's json= rejects non-finite values itself.
    values = {"temperature": "18", "qod_score": "0.9"}
    observed = datetime.now(UTC) - timedelta(minutes=1)

    async def get(self, url, **kwargs):
        nonlocal observed
        observed += timedelta(seconds=1)
        body = (
            '{"id":"roof","current_weather":{"timestamp":"%s","temperature":%s},'
            '"metrics":{"qod_score":%s}}'
            % (observed.isoformat(), values["temperature"], values["qod_score"])
        )
        return httpx.Response(200, content=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    return DeviceConfig(id="wire", station_id="roof", api_token="test-token"), values


@pytest.mark.anyio
@pytest.mark.parametrize("field", ["temperature", "qod_score"])
@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity", "1e999", "-1e999"])
async def test_nonfinite_reading_never_replaces_last_good_state(station, monkeypatch, field, literal):
    config, values = station
    deliveries = []
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: deliveries.append(kw["metrics"]))
    await state.apply_config(config)
    try:
        entry = state.get_entry_or_404(config.id)
        original = entry["last_success_at"]
        task = state._poll_tasks[config.id]
        values["temperature"] = "99"
        values[field] = literal
        snapshot = await state.refresh_entry(entry)
        assert snapshot["error_class"] == "provider_contract"
        assert snapshot["stale"] is True and snapshot["available"] is False
        assert snapshot["temperature_c"] == 18 and snapshot["qod_score"] == 0.9
        assert snapshot["last_success_at"] == original
        assert entry["latest_metrics"] == deliveries[0]
        json.dumps(state.registry.state_snapshots[config.id], allow_nan=False)

        with pytest.raises(HTTPException) as rejected:
            await state.apply_config(config)
        assert rejected.value.status_code == 422
        assert "provider_contract" in rejected.value.detail
        assert state.get_entry_or_404(config.id) is entry
        assert state._poll_tasks[config.id] is task
        assert len(deliveries) == 2
        assert set(deliveries[1]) == {"connected", "api_latency_ms"}
    finally:
        await state.remove_config(config.id)


@pytest.mark.anyio
@pytest.mark.parametrize("sink", ["telemetry", "event", "registry"])
async def test_poll_retries_publication_then_recovers_and_propagates_cancellation(station, monkeypatch, sink):
    config, values = station
    delays = []
    tick = asyncio.Event()
    sleeping = asyncio.Event()

    async def sleep(delay):
        delays.append(delay)
        sleeping.set()
        await tick.wait()
        tick.clear()

    monkeypatch.setattr(asyncio, "sleep", sleep)
    await state.apply_config(config)
    task = state._poll_tasks[config.id]
    task.add_done_callback(lambda _: sleeping.set())
    entry = state.get_entry_or_404(config.id)
    original = entry["last_success_at"]
    owner, method = {
        "telemetry": (state, "schedule_telemetry_delivery"),
        "event": (type(state.registry), "append_event"),
        "registry": (type(state.registry), "update_state"),
    }[sink]

    def fail(*args, **kwargs):
        raise RuntimeError("private sink failure")

    async def poll_once():
        sleeping.clear()
        tick.set()
        await asyncio.wait_for(sleeping.wait(), timeout=3)
        if task.done():
            await task
            pytest.fail("polling stopped")

    try:
        await asyncio.wait_for(sleeping.wait(), timeout=3)
        values["temperature"] = "23"
        with monkeypatch.context() as patch:
            patch.setattr(owner, method, fail)
            await poll_once()
        assert entry["latest_state"]["temperature_c"] == 18
        assert entry["latest_metrics"]["temperature_c"] == 18
        assert entry["last_success_at"] == original
        if sink != "registry":
            assert entry["latest_state"]["stale"] is True
            assert entry["latest_state"]["error_class"] == "publication"
        assert delays == [300, 600]
        await poll_once()
        assert entry["latest_state"]["temperature_c"] == 23
        assert entry["latest_state"]["available"] is True
        assert entry["consecutive_failures"] == 0
        assert delays[-1] == 300

        def cancel(**kwargs):
            raise asyncio.CancelledError

        monkeypatch.setattr(state, "schedule_telemetry_delivery", cancel)
        tick.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(task), timeout=3)
        assert task.cancelled()
    finally:
        await state.remove_config(config.id)
