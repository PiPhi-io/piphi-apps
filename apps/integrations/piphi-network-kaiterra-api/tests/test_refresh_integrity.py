from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import RUNTIME_HEADERS
from fake_transport import ScriptedTransport

from piphi_network_kaiterra_api import state
from piphi_network_kaiterra_api.kaiterra import (
    KaiterraClient,
    KaiterraReading,
    normalize_latest_reading,
)
from piphi_network_kaiterra_api.main import app
from piphi_network_kaiterra_api.schemas import DeviceConfig


def series(param, when, value):
    return {"param": param, "points": [{"ts": when.isoformat(), "value": value}]}


@pytest.fixture
async def monitor(monkeypatch):
    deliveries = []
    transport = ScriptedTransport([])
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: deliveries.append(kw))
    monkeypatch.setattr(
        state.runtime_data, "client_factory", lambda **kw: KaiterraClient(transport=transport, **kw)
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=RUNTIME_HEADERS
    ) as client:
        try:
            yield transport.responses, deliveries, client
        finally:
            await state.shutdown()


async def configure(responses, key, data):
    responses.extend([httpx.Response(200, json={"data": data}), httpx.Response(200, json={})])
    await state.apply_config(DeviceConfig(
        id=key, device_udid=f"46048117-86a7-488e-9c58-708f3470ee1{key}", api_key="test-key",
    ))


@pytest.mark.anyio
async def test_mixed_channels_keep_only_fresh_values_at_their_own_source_times(monitor):
    responses, deliveries, client = monitor
    now = datetime.now(UTC)
    earlier = now - timedelta(minutes=3)
    await configure(responses, "1", [
        series("rco2", now - timedelta(hours=1), 1200),
        series("rtemp", now, 22),
        series("rhumid", earlier, 43),
    ])
    snapshot = (await client.get("/state")).json()["entries"]["1"]["latest_state"]
    assert snapshot["available"] and "co2_ppm" not in snapshot
    assert snapshot["temperature_c"] == 22 and snapshot["humidity_percent"] == 43
    assert all("co2_ppm" not in d["metrics"] and "co2_ppm" not in d["units"] for d in deliveries)
    assert [(d["timestamp"], d["metrics"]["humidity_percent"]) for d in deliveries
            if "humidity_percent" in d["metrics"]] == [(earlier.isoformat(), 43)]
    assert "co2_ppm" in (await client.get("/entities")).json()["entities"][0]["capabilities"]
    assert "co2_ppm" not in snapshot.get("last_known", {})


@pytest.mark.anyio
async def test_diagnostics_use_fetch_time_without_retiming_sensors(monitor):
    responses, deliveries, client = monitor
    observed = datetime.now(UTC) - timedelta(minutes=4)
    await configure(responses, "1", [series("rtemp", observed, 22)])
    snapshot = (await client.get("/state")).json()["entries"]["1"]["latest_state"]
    assert [(d["timestamp"], set(d["metrics"])) for d in deliveries] == [
        (observed.isoformat(), {"temperature_c"}),
        (snapshot["fetched_at"], {"connected", "api_latency_ms"}),
    ]


@pytest.mark.anyio
async def test_partial_refresh_keeps_missing_channel_history_and_capabilities(monitor):
    responses, deliveries, client = monitor
    now = datetime.now(UTC) - timedelta(seconds=2)
    await configure(responses, "1", [series("rco2", now, 520)])
    deliveries.clear()
    for data in (
        [series("rco2", now - timedelta(hours=1), 1200), series("rtemp", now - timedelta(seconds=1), 22)],
        [series("rtemp", now, 23)],
    ):
        responses.extend([httpx.Response(200, json={"data": data}), httpx.Response(200, json={})])
        snapshot = await state.refresh_entry(state.registry.get("1"))
        assert snapshot["available"] and "co2_ppm" not in snapshot
        assert snapshot["last_known"]["co2_ppm"] == {
            "value": 520, "observed_at": now.isoformat(), "stale": True,
        }
        assert "co2_ppm" in (await client.get("/entities")).json()["entities"][0]["capabilities"]
    assert all("co2_ppm" not in d["metrics"] for d in deliveries)
    responses.extend([
        httpx.Response(200, json={"data": [series("rco2", now + timedelta(seconds=1), 530)]}),
        httpx.Response(200, json={}),
    ])
    recovered = await state.refresh_entry(state.registry.get("1"))
    assert recovered["co2_ppm"] == 530 and "co2_ppm" not in recovered["last_known"]
    assert [d["metrics"]["co2_ppm"] for d in deliveries if "co2_ppm" in d["metrics"]] == [530]


@pytest.mark.anyio
async def test_stale_only_refresh_fails_without_delivery_or_advancing_success(monitor):
    responses, deliveries, client = monitor
    now = datetime.now(UTC)
    await configure(responses, "1", [series("rtemp", now, 22)])
    last_good = state.registry.get("1")["last_success_at"]
    deliveries.clear()
    responses.extend([
        httpx.Response(200, json={"data": [series("rtemp", now - timedelta(hours=1), 20)]}),
        httpx.Response(200, json={}),
    ])
    result = await client.post("/command", json={"command": "refresh", "config_id": "1"})
    assert result.status_code == 503
    assert not deliveries
    snapshot = state.registry.state_snapshots["1"]["state"]
    assert snapshot["stale"] and not snapshot["available"]
    assert snapshot["last_success_at"] == last_good
    assert snapshot["last_known"]["temperature_c"] == {
        "value": 22, "observed_at": now.isoformat(), "stale": True,
    }


@pytest.mark.anyio
@pytest.mark.parametrize("payload", [
    {"command": "refresh", "config_id": "1"},
    {"command": "sync_cloud", "config_id": "1"},
    {"command": "sync_cloud"},
])
async def test_provider_failure_fails_command_even_with_other_healthy_devices(monitor, payload):
    responses, deliveries, client = monitor
    data = [series("rtemp", datetime.now(UTC), 22)]
    for key in ("1", "2"):
        await configure(responses, key, data)
    deliveries.clear()
    responses.append(httpx.Response(401))
    if "config_id" not in payload:
        responses.extend([httpx.Response(200, json={"data": data}), httpx.Response(200, json={})])
    result = await client.post("/command", json=payload)
    assert result.status_code == 503
    assert state.registry.state_snapshots["1"]["state"]["reauth_required"]
    assert {d["config_id"] for d in deliveries} == (set() if "config_id" in payload else {"2"})


@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_conflicting_newest_points_never_choose_an_arbitrary_value(split, reverse):
    now = datetime.now(UTC)
    first = series("rtvoc", now, 5)
    second = series("tvoc", now, 6)
    pair = [second, first] if reverse else [first, second]
    if not split:
        pair = [{"param": "tvoc", "points": [row["points"][0] for row in pair]}]
    earlier = now - timedelta(seconds=30)
    sibling = series("rtemp", earlier, 0)
    metrics, units, timestamp = normalize_latest_reading({"data": [
        series("tvoc", earlier, 1), *pair, sibling, sibling,
        series("rco2", now + timedelta(seconds=30), 850),
        {"param": "rhumid", "points": [{"value": 43}]},
    ]})
    assert metrics == {"temperature_c": 0}
    assert units == {"temperature_c": "C"}
    assert timestamp == earlier.isoformat()


@pytest.mark.anyio
@pytest.mark.parametrize("bad_time", ["missing", "naive", "future", "regression", "conflict"])
async def test_envelope_cannot_promote_untrusted_channel_or_replace_history(monitor, monkeypatch, bad_time):
    responses, deliveries, client = monitor
    now = datetime.now(UTC)
    good = now - timedelta(minutes=2)
    sibling = now - timedelta(seconds=30)
    await configure(responses, "1", [series("rco2", good, 520)])
    deliveries.clear()
    times = {
        "missing": {}, "naive": {"co2_ppm": good.replace(tzinfo=None)},
        "future": {"co2_ppm": now + timedelta(minutes=1)},
        "regression": {"co2_ppm": good - timedelta(seconds=1)},
        "conflict": {"co2_ppm": good},
    }[bad_time]

    async def latest(_udid):
        return KaiterraReading(
            metrics={"co2_ppm": 990, "temperature_c": 20, "connected": True},
            units={"co2_ppm": "ppm", "temperature_c": "C"}, latest_timestamp=now.isoformat(),
            latency_ms=2, observed_at=now, fetched_at=now,
            metric_times={**times, "temperature_c": sibling},
        )

    monkeypatch.setattr(state.runtime_data.clients["1"], "latest_reading", latest)
    # Second poll must also check the watermark in last_known, not just live values.
    for _ in range(2):
        responses.append(httpx.Response(200, json={}))
        response = await client.post("/command", json={"command": "refresh", "config_id": "1"})
        assert response.status_code == 200
        snapshot = response.json()["state"]
        assert snapshot["available"] and snapshot["temperature_c"] == 20
        assert "co2_ppm" not in snapshot
        assert snapshot["last_known"]["co2_ppm"] == {
            "value": 520, "observed_at": good.isoformat(), "stale": True,
        }
        assert snapshot["metric_observed_at"] == {"temperature_c": sibling.isoformat()}
        assert snapshot["source_observed_at"] == sibling.isoformat()
        assert snapshot["latest_timestamp"] == sibling.isoformat()
    assert all("co2_ppm" not in d["metrics"] and "co2_ppm" not in d["units"] for d in deliveries)
    assert [d["timestamp"] for d in deliveries if "temperature_c" in d["metrics"]] == [sibling.isoformat()] * 2
    assert all(d["timestamp"] == now.isoformat() for d in deliveries if "connected" in d["metrics"])


@pytest.mark.anyio
@pytest.mark.parametrize("target", [{}, {"config_id": "1"}])
async def test_only_regressed_reading_fails_manual_refresh_and_sdk_receipt(monitor, target):
    responses, deliveries, client = monitor
    good = datetime.now(UTC) - timedelta(minutes=1)
    await configure(responses, "1", [series("rtemp", good, 22)])
    last_success = state.registry.get("1")["last_success_at"]
    deliveries.clear()
    for _ in range(2):
        responses.extend([
            httpx.Response(200, json={"data": [series("rtemp", good - timedelta(seconds=5), 18)]}),
            httpx.Response(200, json={}),
        ])
    command = await client.post("/command", json={"command": "refresh", "config_id": "1"})
    assert command.status_code == 503
    result = (await client.get("/state", params={
        **target, "refresh": True, "refresh_request_id": "retry",
    })).json()
    assert result["refresh"]["status"] == "failed" and not result["refresh"]["performed"]
    snapshot = result["entries"]["1"]["latest_state"]
    assert snapshot["stale"] and not snapshot["available"] and snapshot["connected"]
    assert snapshot["last_success_at"] == last_success
    assert snapshot["last_known"]["temperature_c"] == {
        "value": 22, "observed_at": good.isoformat(), "stale": True,
    }
    assert not deliveries
