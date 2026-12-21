from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from piphi_runtime_kit_python import RUNTIME_CONFIG_SNAPSHOT_PATH_ENV_NAME
from piphi_runtime_testkit_python import assert_telemetry_sent

from com_piphi_await_element.app import app
from com_piphi_await_element.contract.command import router as command_module
from com_piphi_await_element.contract.config import routes
from com_piphi_await_element.contract.discovery import discovery
from com_piphi_await_element.contract.health.router import diagnostics_report
from com_piphi_await_element.lib import lifespan
from com_piphi_await_element.lib.awair_client import (
    AwairLocalClient,
    AwairTransportError,
    fake_awair_transport,
    normalize_payload,
    resolve_local_host,
)
from com_piphi_await_element.lib.logging import configure_logging, redact
from com_piphi_await_element.lib.schemas import AwairElement
from com_piphi_await_element.lib.store import registry, runtime_context

ROOT = Path(__file__).resolve().parents[1]
HEADERS = {"X-PiPhi-Integration-Token": "runtime-secret", "X-Container-Id": "runtime-awair"}
READING = {
    "timestamp": "2026-05-13T14:55:28.665Z",
    "score": 55,
    "temp": 22.1,
    "humid": 47.5,
    "dew_point": 14.65,
    "abs_humid": 12.13,
    "co2": 612,
    "voc": 105,
    "pm25": 3,
}


class FakeClient:
    def __init__(self, readings=None) -> None:
        self.readings = list(readings or [READING, READING])
        self.closed = False

    async def latest(self):
        value = self.readings.pop(0) if len(self.readings) > 1 else self.readings[0]
        if isinstance(value, Exception):
            raise value
        return normalize_payload(value)

    async def close(self) -> None:
        self.closed = True

    async def device_info(self):
        return {"device_identity": "awair-element_12345", "firmware": "1.4.1"}


@pytest.mark.anyio
async def test_private_device_identity_and_address_are_not_logged(caplog) -> None:
    identity = "AWAIR-ELEM-PRIVATE123"
    private_address = "192.168.50.23"
    caplog.set_level(logging.INFO)
    configure_logging("INFO")

    listener = lifespan.ZeroConfGlobalListener(SimpleNamespace())
    lifespan.config[f"{identity}._http._tcp.local."] = {"addresses": [private_address]}
    listener.remove_service(None, "_http._tcp.local.", f"{identity}._http._tcp.local.")

    client = AwairLocalClient(
        configured_host=private_address,
        resolved_host=private_address,
        transport=fake_awair_transport(READING),
    )
    try:
        await client.latest()
    finally:
        await client.close()

    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING
    assert identity not in caplog.text
    assert private_address not in caplog.text


@pytest.fixture(autouse=True)
async def reset_runtime(monkeypatch, request):
    monkeypatch.setattr(routes, "_now", lambda: "2026-05-13T14:56:00Z")
    monkeypatch.delenv("PIPHI_AWAIR_NATIVE_PULL_ONLY", raising=False)
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "runtime-awair")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-secret")
    if "mock_core" not in request.fixturenames:
        monkeypatch.setattr(routes, "schedule_telemetry_delivery", lambda **_: None)
    yield
    for task in list(routes.runtime_data.tasks.values()):
        task.cancel()
    await asyncio.gather(*routes.runtime_data.tasks.values(), return_exceptions=True)
    for client in list(routes.runtime_data.clients.values()):
        await client.close()
    routes.runtime_data.configs.clear()
    routes.runtime_data.clients.clear()
    routes.runtime_data.tasks.clear()
    routes.runtime_data.locks.clear()
    routes.runtime_data.connector = AwairLocalClient.connect
    registry.entries.clear()
    registry.state_snapshots.clear()
    registry.recent_events.clear()
    runtime_context.auth.container_id = ""
    runtime_context.auth.internal_token = ""


@pytest.mark.anyio
async def test_native_direct_config_never_syncs_child_token_or_sends_telemetry(monkeypatch):
    from unittest.mock import Mock
    monkeypatch.setenv("PIPHI_AWAIR_NATIVE_PULL_ONLY", "true")
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "native-runtime")
    telemetry = Mock(side_effect=AssertionError("native telemetry is disabled"))
    monkeypatch.setattr(routes, "schedule_telemetry_delivery", telemetry)

    async def connector(_):
        return FakeClient()
    routes.runtime_data.connector = connector
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                 headers={"X-PiPhi-Integration-Token": "runtime-secret"}) as client:
        info = await client.post("/device-info", json={"device_ip": "192.168.1.10"})
        assert info.json() == {"device_identity": "awair-element_12345", "firmware": "1.4.1"}
        response = await client.post("/config", json={
            "id": "native-test", "device_ip": "192.168.1.10",
            "device_identity": "awair-element_12345", "container_id": "native-runtime",
        })
        assert response.status_code == 200
        assert (await client.get("/state")).json()["state"]["available"] is True
    telemetry.assert_not_called()
    assert not runtime_context.auth.container_id
    assert not runtime_context.auth.internal_token


@pytest.mark.anyio
async def test_native_lifespan_has_no_discovery_or_core_sync(monkeypatch):
    from unittest.mock import Mock
    monkeypatch.setenv("PIPHI_AWAIR_NATIVE_PULL_ONLY", "true")
    zc = Mock(side_effect=AssertionError("must not browse"))
    core = Mock(side_effect=AssertionError("must not bootstrap outbound auth"))
    monkeypatch.setattr(lifespan, "AsyncZeroconf", zc)
    monkeypatch.setattr(lifespan, "runtime_lifespan", core)
    async with lifespan.lifespan(app):
        pass
    zc.assert_not_called()
    core.assert_not_called()


@pytest.mark.anyio
async def test_pinned_device_info_filters_private_settings_and_detects_replacement():
    info = {"device_uuid": "awair-element_12345", "fw_version": "1.4.1", "ssid": "private-wifi"}
    def handler(request):
        return httpx.Response(200, json=info if request.url.path == "/settings/config/data" else READING)
    client = AwairLocalClient(
        configured_host="192.168.1.10", resolved_host="192.168.1.10",
        transport=httpx.MockTransport(handler),
    )
    try:
        assert await client.device_info() == {"device_identity": "awair-element_12345", "firmware": "1.4.1"}
        client.expected_identity = "awair-element_12345"
        assert (await client.latest())["score"] == 55
        info["device_uuid"] = "awair-element_67890"
        with pytest.raises(AwairTransportError, match="device_identity_mismatch"):
            await client.latest()
    finally:
        await client.close()


@pytest.mark.anyio
async def test_reconnect_preserves_expected_direct_device_identity(monkeypatch):
    monkeypatch.setenv("PIPHI_AWAIR_NATIVE_PULL_ONLY", "true")
    info = {"device_uuid": "awair-element_12345", "fw_version": "1.4.1"}
    def handler(request):
        return httpx.Response(200, json=info if request.url.path == "/settings/config/data" else READING)
    async def connector(host):
        return AwairLocalClient(configured_host=host, resolved_host=host, transport=httpx.MockTransport(handler))
    routes.runtime_data.connector = connector
    await routes.apply_device_config(AwairElement(
        id="replacement-test", device_ip="192.168.1.20", device_identity="awair-element_12345",
    ))
    info["device_uuid"] = "awair-element_67890"
    for _ in range(2):
        with pytest.raises(HTTPException) as exc:
            await routes.trigger_refresh("replacement-test")
        assert exc.value.detail == {"error": "device_identity_mismatch"}
        assert registry.state_snapshots["replacement-test"]["state"]["available"] is False


@pytest.mark.anyio
async def test_auth_fails_closed_and_only_health_is_public(monkeypatch) -> None:
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        for path in ("/entities", "/diagnostics", "/discover", "/manifest.json"):
            assert (await client.get(path)).status_code == 503
        monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-secret")
        assert (await client.get("/entities")).status_code == 401
        assert (
            await client.get(
                "/entities", headers=HEADERS
            )
        ).status_code == 200


@pytest.mark.anyio
async def test_refresh_command_requires_exact_configured_target(monkeypatch) -> None:
    device_id = routes.stable_device_id("AWAIR-ELEM-COMMAND")
    registry.set("command-config", {"config_id": "command-config", "device_id": device_id})

    async def refresh(config_id: str):
        return {"config_id": config_id, "device_id": device_id, "state": {"score": 55}}

    monkeypatch.setattr(command_module, "trigger_refresh", refresh)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", headers=HEADERS) as client:
        missing = await client.post("/command", json={"command": "refresh"})
        mismatch = await client.post(
            "/command",
            json={
                "command": "refresh",
                "target": {"config_id": "command-config", "device_id": "wrong"},
            },
        )
        accepted = await client.post(
            "/command",
            json={
                "command": "refresh",
                "target": {"config_id": "command-config", "device_id": device_id},
            },
            headers={"X-PiPhi-Idempotency-Key": "awair-read-only-refresh-1"},
        )
    assert missing.status_code == 400
    assert mismatch.status_code == 409
    assert accepted.status_code == 200
    assert accepted.json()["state"]["score"] == 55


@pytest.mark.anyio
async def test_host_policy_rejects_public_loopback_mixed_dns_and_url_syntax(monkeypatch) -> None:
    for host in ("8.8.8.8", "127.0.0.1", "http://192.168.1.2", "user@192.168.1.2"):
        with pytest.raises(AwairTransportError):
            await resolve_local_host(host)

    async def mixed(*_args, **_kwargs):
        return [(2, 1, 6, "", ("192.168.1.10", 80)), (2, 1, 6, "", ("8.8.4.4", 80))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", mixed)
    with pytest.raises(AwairTransportError, match="non_local_address"):
        await resolve_local_host("awair.local")


@pytest.mark.anyio
async def test_fake_transport_is_deterministic_redirect_free_and_socket_free(monkeypatch) -> None:
    async def pinned(_host: str) -> str:
        return "192.168.1.20"

    monkeypatch.setattr(
        "com_piphi_await_element.lib.awair_client.resolve_local_host", pinned
    )
    first = await AwairLocalClient.connect(
        "awair.local", transport=fake_awair_transport(READING)
    )
    second = await AwairLocalClient.connect(
        "awair.local", transport=fake_awair_transport(READING)
    )
    assert await first.latest() == await second.latest()
    assert "power_on" not in await first.latest()
    await first.close()
    await second.close()

    client = AwairLocalClient(
        configured_host="awair.local",
        resolved_host="192.168.1.20",
        transport=fake_awair_transport({}, status_code=302),
    )
    with pytest.raises(AwairTransportError, match="redirect_rejected"):
        await client.latest()
    await client.close()


@pytest.mark.anyio
async def test_connect_before_save_stable_identity_and_failed_change_rollback() -> None:
    original_client = FakeClient()

    async def connect_ok(_host: str):
        return original_client

    routes.runtime_data.connector = connect_ok
    config = AwairElement(
        id="bedroom-config",
        device_ip="192.168.1.20",
        device_identity="AWAIR-ELEM-1450C8",
    )
    await routes.apply_device_config(config)
    entry = registry.get("bedroom-config")
    assert entry is not None
    assert entry["device_id"] == routes.stable_device_id("awair-elem-1450c8")
    assert "device_ip" not in entry

    async def connect_failed(_host: str):
        raise AwairTransportError("unreachable")

    routes.runtime_data.connector = connect_failed
    with pytest.raises(HTTPException) as raised:
        await routes.apply_device_config(config.model_copy(update={"device_ip": "192.168.1.21"}))
    assert raised.value.detail == {"error": "unreachable"}
    assert routes.runtime_data.clients["bedroom-config"] is original_client
    assert routes.runtime_data.configs["bedroom-config"].device_ip == "192.168.1.20"
    assert original_client.closed is False


@pytest.mark.anyio
@pytest.mark.parametrize(
    "device_time, recovered_at, temperature",
    [
        pytest.param(READING["timestamp"], READING["timestamp"], 22.1, id="identical"),
        pytest.param(READING["timestamp"], "2026-05-13T14:56:30Z", 23.5, id="delayed"),
    ],
)
async def test_runtime_testkit_receives_only_validated_awair_telemetry(
    mock_core, monkeypatch, device_time, recovered_at, temperature
) -> None:
    client = FakeClient([
        {**READING, "timestamp": device_time},
        AwairTransportError("unreachable"),
        AwairTransportError("unreachable"),
        {**READING, "timestamp": recovered_at, "temp": temperature},
    ])
    now = "2026-05-13T14:56:00Z"
    monkeypatch.setattr(routes, "_now", lambda: now)

    async def delivery(count):
        async with asyncio.timeout(8):
            while len(mock_core.telemetry_requests) < count:
                await asyncio.sleep(0.01)
        return mock_core.telemetry_requests[count - 1].json_body

    async def assert_success(count, sample_time, expected_temperature):
        first = await delivery(count - 1)
        assert not {"temperature", "available"} <= first["metrics"].keys()
        await delivery(count)
        # The two independently scheduled SDK requests can arrive in either order.
        pair = mock_core.telemetry_requests[count - 2:count]
        readings, = [r.json_body for r in pair if "temperature" in r.json_body["metrics"]]
        health, = [r.json_body for r in pair if "available" in r.json_body["metrics"]]
        assert health["timestamp"] == now
        assert not health.get("units")
        assert health["metrics"] == {
            "available": True, "stale": False, "consecutive_failures": 0,
            "last_success_at": now, "error_category": "",
        }
        assert readings["timestamp"] == sample_time
        expected = normalize_payload({**READING, "temp": expected_temperature})
        expected.pop("timestamp")
        assert readings["metrics"] == expected
        assert readings["units"]["temperature"] == "°C"
        for payload in (readings, health):
            assert payload["device_id"] == routes.stable_device_id("AWAIR-ELEM-TELEMETRY")
            assert payload["config_id"] == "telemetry-config"

    async def connect(_host: str):
        return client

    routes.runtime_data.connector = connect
    monkeypatch.setattr(routes.telemetry_client, "core_base_url", mock_core.base_url)
    runtime_context.auth.update(container_id="runtime-awair", internal_token="runtime-secret")
    config = AwairElement(
        id="telemetry-config",
        config_id="telemetry-config",
        container_id="runtime-awair",
        device_ip="192.168.1.20",
        device_identity="AWAIR-ELEM-TELEMETRY",
    )
    await routes.apply_device_config(config)
    await assert_success(2, device_time, 22.1)
    request = assert_telemetry_sent(
        mock_core,
        device_id=routes.stable_device_id("AWAIR-ELEM-TELEMETRY"),
    )
    headers = {key.lower(): value for key, value in request.headers.items()}
    assert headers["x-container-id"] == "runtime-awair"
    assert headers["x-piphi-integration-token"] == "runtime-secret"
    fresh = registry.state_snapshots["telemetry-config"]["state"].copy()
    assert fresh.get("timestamp") == device_time
    assert fresh["last_success_at"] == now

    for count, now in enumerate(("2026-05-13T14:57:00Z", "2026-05-13T14:58:00Z"), 1):
        with pytest.raises(HTTPException) as failure:
            await routes.trigger_refresh("telemetry-config")
        assert failure.value.status_code == 503
        stale = registry.state_snapshots["telemetry-config"]["state"]
        assert stale.get("timestamp") == device_time
        assert stale["temperature"] == fresh["temperature"]
        assert stale["last_success_at"] == fresh["last_success_at"]
        assert stale["stale"] is True and stale["available"] is False
        health = await delivery(count + 2)
        assert health["timestamp"] == now
        assert not health.get("units")
        assert health["metrics"] == {
            "available": False, "stale": True, "error_category": "unreachable",
            "consecutive_failures": count,
        }

    now = "2026-05-13T15:00:00Z"
    await routes.trigger_refresh("telemetry-config")
    await assert_success(6, recovered_at, temperature)
    restored = registry.state_snapshots["telemetry-config"]["state"]
    assert restored.get("timestamp") == recovered_at
    assert restored["available"] is True and restored["stale"] is False
    assert not restored.get("error_category")
    now = "2026-05-13T15:02:00Z"
    with pytest.raises(HTTPException) as frozen:
        await routes.trigger_refresh("telemetry-config")
    assert frozen.value.status_code == 503
    health = await delivery(7)
    assert health["timestamp"] == now
    assert health["metrics"]["available"] is True and health["metrics"]["stale"] is True
    assert "temperature" not in health["metrics"]


@pytest.mark.anyio
@pytest.mark.parametrize("timestamp", [
    None, 123, "", "invalid", "2026-05-13T14:55:00", "2026-05-13T14:55:00+25:00",
    "2026-05-13T14:56:01Z", "2026-05-13T14:50:59Z", "1970-01-01T00:00:00Z",
])
async def test_reachable_awair_without_current_sample_sends_only_health(
    monkeypatch, timestamp,
):
    payload = {"co2": 745}
    if timestamp is not None:
        payload["timestamp"] = timestamp

    async def connect(host):
        return await AwairLocalClient.connect(host, transport=fake_awair_transport(payload))

    routes.runtime_data.connector = connect
    deliveries = []
    monkeypatch.setattr(routes, "schedule_telemetry_delivery", lambda **kw: deliveries.append(kw))
    await routes.apply_device_config(AwairElement(
        id="clock", device_ip="192.168.1.20", device_identity="AWAIR-ELEM-CLOCK",
    ))
    state = registry.state_snapshots["clock"]["state"]
    assert state["available"] is True and state["stale"] is True
    assert "co2" not in state and "timestamp" not in state
    health, = deliveries
    assert health["timestamp"] == "2026-05-13T14:56:00Z"
    assert health["metrics"] == state


@pytest.mark.anyio
async def test_humidity_only_recovery_replaces_cached_temperature(monkeypatch):
    sample = READING
    deliveries = []

    def peer(request):
        assert request.url.path == "/air-data/latest"
        if sample is None:
            raise httpx.ConnectError("offline", request=request)
        return httpx.Response(200, json=sample)

    async def connect(host):
        return await AwairLocalClient.connect(host, transport=httpx.MockTransport(peer))

    routes.runtime_data.connector = connect
    monkeypatch.setattr(routes, "schedule_telemetry_delivery", lambda **kw: deliveries.append(kw))
    await routes.apply_device_config(AwairElement(
        id="room", device_ip="192.168.1.20", device_identity="AWAIR-ELEM-ROOM",
    ))
    assert registry.state_snapshots["room"]["state"]["temperature"] == READING["temp"]
    deliveries.clear()

    sample = None
    with pytest.raises(HTTPException) as failure:
        await routes.trigger_refresh("room")
    assert failure.value.status_code == 503
    stale = registry.state_snapshots["room"]["state"]
    assert stale["stale"] is True and stale["temperature"] == READING["temp"]
    failed_health, = deliveries
    assert failed_health["metrics"]["available"] is False
    assert "temperature" not in failed_health["metrics"]
    deliveries.clear()

    sample = {"timestamp": "2026-05-13T14:55:55Z", "humid": 52}
    await routes.trigger_refresh("room")
    health, reading = deliveries
    assert health["metrics"]["available"] is True and health["metrics"]["stale"] is False
    assert "temperature" not in health["metrics"]
    assert reading["metrics"] == {"humidity": 52}
    assert reading["units"]["humidity"] == "%"
    assert reading["timestamp"] == sample["timestamp"]
    recovered = registry.state_snapshots["room"]["state"]
    assert recovered["timestamp"] == sample["timestamp"] and recovered["humidity"] == 52
    assert "temperature" not in recovered


@pytest.mark.anyio
@pytest.mark.parametrize("native", [True, False])
async def test_frozen_awair_peers_age_independently_and_recover(monkeypatch, native):
    now = "2026-05-13T14:56:00Z"
    monkeypatch.setattr(routes, "_now", lambda: now)
    if native:
        monkeypatch.setenv("PIPHI_AWAIR_NATIVE_PULL_ONLY", "true")
    deliveries = []
    monkeypatch.setattr(routes, "schedule_telemetry_delivery", lambda **kw: deliveries.append(kw))
    peers = {f"192.168.1.{i}": dict(READING) for i in range(1, 33)}

    def handler(request):
        assert request.url.path == "/air-data/latest"
        return httpx.Response(200, json=peers[request.url.host])

    async def connect(host):
        return await AwairLocalClient.connect(host, transport=httpx.MockTransport(handler))

    routes.runtime_data.connector = connect
    await asyncio.gather(*(routes.apply_device_config(AwairElement(
        id=host, device_ip=host, device_identity=f"AWAIR-ELEM-{host.split('.')[-1]}",
    )) for host in peers))
    deliveries.clear()
    now = "2026-05-13T15:01:00Z"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=HEADERS) as api:
        cached = (await api.get("/state", params={"device_id": "192.168.1.1"})).json()["state"]
        assert cached["stale"] is True and cached["timestamp"] == READING["timestamp"]
        assert not deliveries
        for i, sample in enumerate(peers.values()):
            sample["temp"] = 26
            if i % 2:
                sample["timestamp"] = "2026-05-13T17:00:55+02:00"
        results = await asyncio.gather(*(api.post("/command", json={
            "command": "refresh", "target": {"config_id": host},
        }) for host in peers))
        for i, (host, response) in enumerate(zip(peers, results, strict=True)):
            state = registry.state_snapshots[host]["state"]
            assert state["available"] is True and state["stale"] is (i % 2 == 0)
            assert state["temperature"] == (26 if i % 2 else 22.1)
            assert response.status_code == (200 if i % 2 else 503)
        readings = [d for d in deliveries if "temperature" in d["metrics"]]
        assert len(deliveries) == (0 if native else 48)
        assert len(readings) == (0 if native else 16)
        assert all(d["timestamp"] == "2026-05-13T17:00:55+02:00" for d in readings)
        for sample in peers.values():
            sample["timestamp"] = now
        recovered = await asyncio.gather(*(routes.trigger_refresh(host) for host in peers))
        assert all(not r["state"]["stale"] and r["state"]["temperature"] == 26 for r in recovered)


@pytest.mark.anyio
async def test_aggregate_refresh_isolates_failed_peers_and_ages_results(monkeypatch):
    monkeypatch.setenv("PIPHI_AWAIR_NATIVE_PULL_ONLY", "true")
    now = "2026-05-13T14:56:00Z"
    monkeypatch.setattr(routes, "_now", lambda: now)
    hosts = [f"192.168.1.{i}" for i in range(1, 17)]
    refreshed = set()

    async def handler(request):
        nonlocal now
        host = request.url.host
        if host not in refreshing:
            return httpx.Response(200, json=READING)
        refreshed.add(host)
        if host == hosts[0]:
            return httpx.Response(200, json=READING)
        if host == hosts[1]:
            return httpx.Response(503)
        if host == hosts[-1]:
            await asyncio.sleep(0)
            now = "2026-05-13T15:01:01Z"
        timestamp = "2026-05-13T14:56:00Z" if host == hosts[2] else "2026-05-13T15:00:59Z"
        return httpx.Response(200, json={"timestamp": timestamp, "co2": 800})

    async def connect(host):
        return await AwairLocalClient.connect(host, transport=httpx.MockTransport(handler))

    refreshing = set()
    routes.runtime_data.connector = connect
    for i, host in enumerate(hosts):
        await routes.apply_device_config(AwairElement(
            id=host, device_ip=host, device_identity=f"AWAIR-ELEM-{i}",
        ))
    refreshing.update(hosts)
    now = "2026-05-13T15:00:59Z"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=HEADERS) as api:
        result = (await api.get("/state?refresh=true&refresh_request_id=multi")).json()
    assert result["refresh"]["status"] == "failed"
    assert refreshed == set(hosts)
    states = [result["entries"][host]["latest_state"] for host in hosts]
    assert states[0]["stale"] and states[0]["available"]
    assert states[1]["stale"] and not states[1]["available"]
    assert states[2]["timestamp"] == "2026-05-13T14:56:00Z" and states[2]["stale"]
    assert all(not state["stale"] and state["co2"] == 800 for state in states[3:])


@pytest.mark.anyio
async def test_delayed_observation_cannot_replace_newer_sample_and_equal_recovers(monkeypatch):
    deliveries = []
    monkeypatch.setattr(routes, "schedule_telemetry_delivery", lambda **kw: deliveries.append(kw))
    payload = dict(READING)

    async def connect(host):
        return await AwairLocalClient.connect(host, transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=payload)
        ))

    routes.runtime_data.connector = connect
    await routes.apply_device_config(AwairElement(
        id="delay", device_ip="192.168.1.20", device_identity="AWAIR-ELEM-DELAY",
    ))
    deliveries.clear()
    payload.update(timestamp="2026-05-13T16:55:28.664+02:00", temp=40)
    with pytest.raises(HTTPException) as rejected:
        await routes.trigger_refresh("delay")
    assert rejected.value.status_code == 503
    cached = registry.state_snapshots["delay"]["state"]
    assert cached["timestamp"] == READING["timestamp"] and cached["temperature"] == 22.1
    assert cached["stale"] and cached["available"]
    health, = deliveries
    assert "temperature" not in health["metrics"]
    payload.update(READING)
    monkeypatch.setattr(routes, "_now", lambda: "2026-05-13T14:59:00Z")
    recovered = (await routes.trigger_refresh("delay"))["state"]
    assert not recovered["stale"] and recovered["timestamp"] == READING["timestamp"]
    assert deliveries[-1]["timestamp"] == READING["timestamp"]
    assert deliveries[-1]["metrics"]["temperature"] == 22.1


@pytest.mark.anyio
async def test_commit_failure_rolls_back_and_closes_candidate(monkeypatch) -> None:
    original, candidate = FakeClient(), FakeClient()
    clients = iter([original, candidate])

    async def connect(_host: str):
        return next(clients)

    routes.runtime_data.connector = connect
    config = AwairElement(id="rollback", device_ip="192.168.1.20", device_identity="AWAIR-ELEM-A")
    await routes.apply_device_config(config)
    original_entry = registry.get("rollback")

    def fail_publish(*_args, **_kwargs):
        raise RuntimeError("commit failed")

    monkeypatch.setattr(routes, "schedule_telemetry_delivery", fail_publish)
    with pytest.raises(RuntimeError, match="commit failed"):
        await routes.apply_device_config(config.model_copy(update={"device_ip": "192.168.1.21"}))
    assert registry.get("rollback") is original_entry
    assert routes.runtime_data.clients["rollback"] is original
    assert candidate.closed is True


@pytest.mark.anyio
async def test_stale_last_good_recovery_removal_and_bounded_retry(monkeypatch) -> None:
    client = FakeClient([READING, AwairTransportError("unreachable"), READING])

    async def connect(_host: str):
        return client

    routes.runtime_data.connector = connect
    config = AwairElement(id="recovery", device_ip="192.168.1.20", device_identity="AWAIR-ELEM-B")
    await routes.apply_device_config(config)
    with pytest.raises(HTTPException):
        await routes.trigger_refresh("recovery")
    stale = registry.state_snapshots["recovery"]["state"]
    assert stale["stale"] is True and stale["temperature"] == 22.1
    restored = await routes.trigger_refresh("recovery")
    assert restored["state"]["stale"] is False
    assert await routes.remove_device_config("recovery") is True
    assert client.closed is True and registry.get("recovery") is None

    calls = 0
    registry.set("bounded", {"config_id": "bounded"})
    routes.runtime_data.configs["bounded"] = config.model_copy(update={"id": "bounded"})

    async def no_wait(_delay):
        return None

    async def fail_three(_config_id):
        nonlocal calls
        calls += 1
        if calls == 3:
            registry.remove("bounded")
        raise HTTPException(status_code=503)

    monkeypatch.setattr(routes.asyncio, "sleep", no_wait)
    monkeypatch.setattr(routes, "trigger_refresh", fail_three)
    await routes._poll("bounded")
    assert calls == 3


@pytest.mark.anyio
async def test_mounted_snapshot_alone_cannot_activate_devices(monkeypatch, tmp_path) -> None:
    seen = {}

    async def apply_snapshot(snapshot):
        seen["snapshot"] = snapshot

    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps({"container_id": "runtime-awair", "configs": [
        {"id": "mounted", "device_ip": "192.168.1.10", "device_identity": "AWAIR-ELEM-123"},
    ]}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))

    monkeypatch.setattr(lifespan, "restore_runtime_config_snapshot", apply_snapshot)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(503))) as client:
        await lifespan.startup_sync(runtime_context, client)
    assert not seen


@pytest.mark.anyio
async def test_offline_restart_restores_config_and_recovers(monkeypatch) -> None:
    async def offline(_host: str):
        raise AwairTransportError("unreachable")

    routes.runtime_data.connector = offline
    config = AwairElement(
        id="restart-offline",
        device_ip="192.168.1.20",
        device_identity="AWAIR-ELEM-RESTORE",
    )
    response = await routes.restore_device_config(config)
    assert response["metadata"]["restored_offline"] is True
    assert registry.get("restart-offline")["availability"] == "unavailable"

    recovered = FakeClient()

    async def online(_host: str):
        return recovered

    routes.runtime_data.connector = online
    state = await routes.trigger_refresh("restart-offline")
    assert state["state"]["available"] is True
    assert registry.get("restart-offline")["availability"] == "online"
    assert any(event["event_type"] == "device.restored" for event in registry.recent_events)


@pytest.mark.anyio
async def test_discovery_identity_is_stable_and_truthful(monkeypatch) -> None:
    async def verify(_host: str):
        return FakeClient()

    monkeypatch.setattr(discovery, "connector", verify)
    async def connect(_host: str):
        return FakeClient()

    monkeypatch.setattr(discovery, "connector", connect)
    monkeypatch.setattr(
        discovery,
        "config",
        {
            "AWAIR-ELEM-1450C8._http._tcp.local.": {"addresses": ["192.168.1.20"]},
            "Awair Maybe._http._tcp.local.": {"addresses": ["192.168.1.21"]},
            "AWAIR-ELEM-PUBLIC._http._tcp.local.": {"addresses": ["8.8.8.8"]},
        },
    )
    devices = (await discovery.get_discovered_devices()).model_dump()["devices"]
    assert devices == [{
        "id": "AWAIR-ELEM-1450C8",
        "device_id": "AWAIR-ELEM-1450C8",
        "device_identity": "AWAIR-ELEM-1450C8",
        "device_ip": "192.168.1.20",
        "make": "Awair",
        "model": "Element",
        "name": "AWAIR-ELEM-1450C8",
        "port": 80,
    }]


def test_recursive_redaction_and_privacy_safe_diagnostics() -> None:
    value = {"nested": [{"api_token": "secret", "safe": "ok"}], "password_hint": "hidden"}
    assert redact(value) == {
        "nested": [{"api_token": "[REDACTED]", "safe": "ok"}],
        "password_hint": "[REDACTED]",
    }


@pytest.mark.anyio
async def test_diagnostics_are_aggregate_only() -> None:
    registry.set(
        "bedroom-192.168.1.20",
        {
            "config_id": "bedroom-192.168.1.20",
            "device_id": "awair-element:private-identity",
            "availability": "online",
        },
    )
    serialized = (await diagnostics_report()).model_dump_json()
    assert "192.168.1.20" not in serialized
    assert "private-identity" not in serialized
    assert '"online":1' in serialized


def test_manifest_catalog_and_release_contracts_are_consistent() -> None:
    manifest = json.loads((ROOT / "src/manifest.json").read_text())
    app_meta = json.loads((ROOT / "piphi-app.json").read_text())
    catalog = json.loads((ROOT / "capability-catalog.json").read_text())
    behaviors = json.loads((ROOT / "src/behaviors.json").read_text())
    assert manifest["version"] == app_meta["packages"][0]["version"] == "0.1.17"
    assert manifest["identity"]["fields"] == ["device_identity"]
    assert set(manifest["commands"]) == {"refresh"}
    runtime = manifest["runtime"]["linux"]["container"]
    assert RUNTIME_CONFIG_SNAPSHOT_PATH_ENV_NAME == "PIPHI_CONFIG_SNAPSHOT_PATH"
    assert runtime["environment"][RUNTIME_CONFIG_SNAPSHOT_PATH_ENV_NAME] == (
        "/var/lib/piphi/configs.json"
    )
    assert runtime["volumes"] == [
        {"host": "piphi-network-awair-element-data", "container": "/var/lib/piphi", "mode": "rw"}
    ]
    assert [action["id"] for action in behaviors["devices"][0]["actions"]] == ["refresh_readings"]
    assert behaviors["templates"] == []
    implemented = next(entry for entry in catalog["entries"] if entry["status"] == "implemented")
    assert set(implemented["state"]) <= set(manifest["capabilities"])
    assert implemented["actions"] == ["refresh"]


def test_payload_validation_drops_unknowns_and_rejects_fabricated_values() -> None:
    normalized = normalize_payload({**READING, "unknown_vendor_field": 123})
    assert "unknown_vendor_field" not in normalized
    assert normalized["temperature"] == 22.1 and "temp" not in normalized
    with pytest.raises(AwairTransportError, match="invalid_response"):
        normalize_payload({"temp": float("nan")})
    with pytest.raises(AwairTransportError, match="invalid_response"):
        normalize_payload({"score": 101})
    with pytest.raises(AwairTransportError, match="invalid_response"):
        normalize_payload({"timestamp": "only-a-timestamp"})
