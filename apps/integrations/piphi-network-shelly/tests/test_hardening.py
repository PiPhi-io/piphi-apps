from __future__ import annotations

import asyncio
import json
import os
import ssl
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import httpx
import pytest
from aioshelly.const import NOTIFY_WS_CLOSED
from aioshelly.exceptions import ConnectionClosed, InvalidAuthError, RpcCallError
from conftest import FakeShellyClient
from piphi_runtime_testkit_python import build_runtime_headers

from piphi_network_shelly import state
from piphi_network_shelly.main import app
from piphi_network_shelly.routes import discovery
from piphi_network_shelly.runtime_auth import authorize_runtime_request
from piphi_network_shelly.schemas import DeviceConfig
from piphi_network_shelly.shelly_client import (
    AioShellyClient,
    PinnedResolver,
    ShellyAuthError,
    ShellyClientError,
    ShellySnapshot,
    build_ssl_context,
    component_type,
    merge_status,
    resolve_local_host,
)

PACKAGE_ROOT = Path(__file__).parents[1]


def test_declared_gen2_gen3_gen4_component_fixture_matrix_is_bounded() -> None:
    matrix = json.loads((PACKAGE_ROOT / "tests/fixtures/device-matrix.json").read_text())
    assert matrix["kind"] == "deterministic_protocol_fixture_matrix"
    assert matrix["physical_qualification"] is False
    assert {case["device_info"]["gen"] for case in matrix["cases"]} == {2, 3, 4}

    observed_types: set[str] = set()
    for case in matrix["cases"]:
        info = case["device_info"]
        assert info["model"] and info["ver"] and len(info["mac"]) == 12
        snapshot = ShellySnapshot(info, {}, case["status"], frozenset({"Switch.Set"}))
        components, metrics, units = state.normalize_snapshot(snapshot)
        kinds = sorted(component["type"] for component in components)
        assert kinds == case["expected_components"]
        assert all(component["channel"] < 200 for component in components)
        assert set(metrics) == set(units)
        observed_types.update(kinds)

    assert observed_types == {"switch", "input", "pm1", "em1", "em"}


@pytest.mark.parametrize(
    ("scheme", "port", "ca_path", "expected_error"),
    [
        ("http", 80, None, None),
        ("https", 443, None, None),
        ("https", 443, "/app/certs/private-ca.pem", None),
        ("http", 80, "/app/certs/private-ca.pem", "requires HTTPS"),
        ("https", 8443, None, "requires port 443"),
    ],
)
def test_tls_configuration_matrix_fails_closed(
    scheme: str,
    port: int,
    ca_path: str | None,
    expected_error: str | None,
) -> None:
    values = {"id": "tls", "host": "192.168.10.2", "scheme": scheme, "port": port}
    if ca_path:
        values["custom_ca_path"] = ca_path
    if expected_error:
        with pytest.raises(ValueError, match=expected_error):
            DeviceConfig(**values)
        return
    config = DeviceConfig(**values)
    if ca_path:
        assert config.custom_ca_path == ca_path
        return
    context = build_ssl_context(config)
    if scheme == "http":
        assert context is False
    else:
        assert isinstance(context, ssl.SSLContext)
        assert context.check_hostname is True
        assert context.verify_mode == ssl.CERT_REQUIRED


@pytest.mark.parametrize("failure", [FileNotFoundError("missing CA"), ssl.SSLError("bad CA")])
def test_custom_ca_load_failures_are_not_downgraded(
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
) -> None:
    def fail_context(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(ssl, "create_default_context", fail_context)
    config = DeviceConfig(
        id="tls",
        host="192.168.10.2",
        scheme="https",
        custom_ca_path="/app/certs/private-ca.pem",
    )
    with pytest.raises(type(failure)):
        build_ssl_context(config)


class _Response:
    def __init__(self, status: int, payload: object) -> None:
        self.status = status
        self.payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args) -> None:
        return None

    async def json(self):
        return self.payload


class _HTTPSession:
    def __init__(self, response: _Response) -> None:
        self.response = response
        self.requests: list[dict[str, object]] = []

    def post(self, url, **kwargs):
        self.requests.append({"url": str(url), **kwargs})
        return self.response


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "payload", "error"),
    [
        (200, {"result": {"gen": 3}}, None),
        (401, {}, ShellyAuthError),
        (403, {}, ShellyClientError),
        (500, {}, ShellyClientError),
        (200, {"result": []}, ShellyClientError),
    ],
)
async def test_http_auth_and_response_failure_matrix(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    payload: object,
    error: type[Exception] | None,
) -> None:
    client = AioShellyClient(DeviceConfig(id="auth", host="192.168.10.3"))
    client._address = "192.168.10.3"
    session = _HTTPSession(_Response(status, payload))
    monkeypatch.setattr(client, "_ensure_session", lambda: _async_value(session))
    if error:
        with pytest.raises(error):
            await client._http_rpc("Shelly.GetDeviceInfo")
    else:
        assert await client._http_rpc("Shelly.GetDeviceInfo") == {"gen": 3}
        request = session.requests[0]
        assert request["allow_redirects"] is False
        assert request["json"] == {
            "id": 1,
            "src": "piphi",
            "method": "Shelly.GetDeviceInfo",
        }


@pytest.mark.anyio
async def test_mdns_discovery_filters_invalid_services_and_closes_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Service:
        def __init__(self, name: str, addresses: list[str], port: int | None) -> None:
            self.name = name
            self._addresses = addresses
            self.port = port

        def parsed_addresses(self, _version):
            return self._addresses

    class Zeroconf:
        def __init__(self, **_kwargs) -> None:
            self.zeroconf = object()
            self.closed = False

        async def async_close(self) -> None:
            self.closed = True

    class Browser:
        instances: ClassVar[list[Browser]] = []

        def __init__(self, *_args) -> None:
            self.cancelled = False
            self.instances.append(self)

        async def async_cancel(self) -> None:
            self.cancelled = True

    zeroconf = Zeroconf()
    monkeypatch.setattr(discovery, "AsyncZeroconf", lambda **_kwargs: zeroconf)
    monkeypatch.setattr(discovery, "AsyncServiceBrowser", Browser)
    monkeypatch.setattr(discovery.asyncio, "sleep", lambda _delay: _async_value(None))
    monkeypatch.setattr(
        discovery,
        "async_discover_devices",
        lambda *_args, **_kwargs: _async_value(
            [
                Service("Shelly-A._shelly._tcp.local.", ["192.168.20.2"], 80),
                Service("Shelly-B._shelly._tcp.local.", ["192.168.20.3"], 443),
                Service("missing-address", [], 80),
                Service("missing-port", ["192.168.20.4"], None),
            ]
        ),
    )
    devices = await discovery.mdns_discover(timeout=9)
    assert [(item["id"], item["scheme"]) for item in devices] == [
        ("shelly-a", "http"),
        ("shelly-b", "https"),
    ]
    assert zeroconf.closed is True
    assert Browser.instances and all(browser.cancelled for browser in Browser.instances)


@pytest.mark.anyio
async def test_dns_resolution_and_pinned_resolver_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = asyncio.get_running_loop()

    async def local_answers(*_args, **_kwargs):
        return [
            (2, 1, 6, "", ("192.168.20.9", 80)),
            (10, 1, 6, "", ("fe80::1", 80, 0, 0)),
        ]

    monkeypatch.setattr(loop, "getaddrinfo", local_answers)
    assert await resolve_local_host("shelly.local", 80) == "192.168.20.9"
    resolver = PinnedResolver("fe80::1")
    resolved = await resolver.resolve("shelly.local", 443)
    assert resolved[0]["host"] == "fe80::1"
    assert resolved[0]["family"] != 2
    await resolver.close()

    async def failed(*_args, **_kwargs):
        raise OSError("dns unavailable")

    monkeypatch.setattr(loop, "getaddrinfo", failed)
    with pytest.raises(ShellyClientError, match="could not be resolved"):
        await resolve_local_host("shelly.local", 80)


@pytest.mark.anyio
async def test_client_session_url_and_disconnected_paths() -> None:
    client = AioShellyClient(
        DeviceConfig(id="session", host="192.168.20.10", password="digest-secret")
    )
    with pytest.raises(ShellyClientError, match="address is not pinned"):
        await client._ensure_session()
    with pytest.raises(ShellyClientError, match="not connected"):
        client._url("/rpc")
    with pytest.raises(ShellyClientError, match="not connected"):
        await client.snapshot()
    with pytest.raises(ShellyClientError, match="WebSocket is not connected"):
        await client.set_switch(0, True)

    client._address = "192.168.20.10"
    session = await client._ensure_session()
    assert session.trust_env is False
    assert client._url("/rpc").host == "192.168.20.10"
    assert await client._ensure_session() is session
    await client.close()


def test_schema_component_and_partial_merge_failure_boundaries() -> None:
    for host in ("", "https://192.168.1.2", "bad..name", "127.0.0.1", "224.0.0.1"):
        with pytest.raises(ValueError):
            DeviceConfig(id="bad", host=host)
    for path in ("relative.pem", "/tmp/ca.pem", "/app/certs/../escape.pem"):
        with pytest.raises(ValueError):
            DeviceConfig(
                id="bad-ca",
                host="192.168.20.11",
                scheme="https",
                custom_ca_path=path,
            )
    for allowlist in ([-1], [32], [1, 1]):
        with pytest.raises(ValueError):
            DeviceConfig(id="bad-list", host="192.168.20.11", allowed_switches=allowlist)

    assert component_type("switch") is None
    assert component_type("switch:nope") is None
    assert component_type("light:0") is None
    assert merge_status({}, {"switch:0": {"output": True}})["switch:0"]["output"] is True
    assert merge_status({"switch:0": 1}, {"switch:0": {"output": True}})["switch:0"] == {
        "output": True
    }


@pytest.mark.parametrize(
    "path",
    [
        "/app/certs/ca.pem",
        "/app/certs/site/ca.pem",
    ],
)
def test_ca_mount_paths_keep_posix_contract_on_all_hosts(path) -> None:
    config = DeviceConfig(id="ca", host="192.168.10.2", scheme="https", custom_ca_path=path)
    assert config.custom_ca_path == path


@pytest.mark.parametrize(
    "path",
    [
        "/app/certs",
        "/app/certs/../ca.pem",
        "/app/certs/..\\ca.pem",
        "/app/certs/ca.pem:stream",
        "C:/app/certs/ca.pem",
        "//server/app/certs/ca.pem",
    ],
)
def test_ca_mount_paths_reject_escape_and_windows_aliases(path) -> None:
    with pytest.raises(ValueError, match="absolute path under /app/certs"):
        DeviceConfig(id="ca", host="192.168.10.2", scheme="https", custom_ca_path=path)


@pytest.mark.anyio
async def test_component_add_remove_and_channel_churn_force_full_reconciliation(fake_clients) -> None:
    await state.apply_config(DeviceConfig(id="churn", host="192.168.10.4"))
    session = state.sessions["churn"]
    client = fake_clients[0]

    added = deepcopy(client.current.status)
    added["pm1:7"] = {"apower": 12.0, "voltage": 230.0, "current": 0.05}
    client.current = ShellySnapshot(
        client.current.device_info,
        client.current.config,
        added,
        client.current.methods,
    )
    await session._handle_notification(
        "NotifyEvent",
        {"events": [{"component": "sys", "event": "component_added", "ts": 1}]},
    )
    assert session.reconcile_requested.is_set()
    session.reconcile_requested.clear()
    await session.reconcile()
    assert "pm1:7" in {item["key"] for item in state.registry.state_snapshots["churn"]["state"]["components"]}

    removed = deepcopy(client.current.status)
    removed.pop("pm1:7")
    removed.pop("switch:1")
    client.current = ShellySnapshot(
        client.current.device_info,
        client.current.config,
        removed,
        client.current.methods,
    )
    await session._handle_notification(
        "NotifyEvent",
        {"events": [{"component": "sys", "event": "component_removed", "ts": 2}]},
    )
    await session.reconcile()
    keys = {item["key"] for item in state.registry.state_snapshots["churn"]["state"]["components"]}
    assert "pm1:7" not in keys and "switch:1" not in keys


@pytest.mark.anyio
async def test_notification_full_status_malformed_events_disconnect_and_dedupe_bounds(fake_clients) -> None:
    await state.apply_config(DeviceConfig(id="notifications", host="192.168.20.12"))
    session = state.sessions["notifications"]
    await session._handle_notification("NotifyStatus", None)
    assert session.reconcile_requested.is_set()
    session.reconcile_requested.clear()

    full = deepcopy(session.snapshot_data.status)
    full["switch:0"]["output"] = False
    await session._handle_notification("NotifyFullStatus", full)
    assert session.snapshot_data.status["switch:0"]["output"] is False
    await session._handle_notification("NotifyEvent", {"events": "malformed"})
    await session._handle_notification("NotifyEvent", {"events": [None, {"event": ""}]})

    for index in range(state.MAX_EVENT_DEDUP + 10):
        await session._handle_notification(
            "NotifyEvent",
            {"events": [{"component": "input:0", "event": "push", "ts": index}]},
        )
    assert len(session.seen_events) == state.MAX_EVENT_DEDUP

    session._mark_unavailable("already-down")
    event_count = len(state.registry.recent_events)
    session._mark_unavailable("still-down")
    assert len(state.registry.recent_events) == event_count

    with pytest.raises(ShellyClientError, match="websocket disconnected"):
        await session._handle_notification(NOTIFY_WS_CLOSED, None)


@pytest.mark.anyio
async def test_unexpected_reconciliation_failure_isolated_and_recovers(fake_clients) -> None:
    await state.apply_config(
        DeviceConfig(
            id="loop-recovery",
            host="192.168.20.15",
            reconcile_interval_seconds=15,
        )
    )
    session = state.sessions["loop-recovery"]
    client = fake_clients[0]
    client.unexpected_snapshot_failures = 1
    session.reconcile_requested.set()
    session.notify("NotifyStatus", {"seq": 1, "switch:0": {"apower": 2.0}})
    deadline = asyncio.get_running_loop().time() + 3
    while client.connect_count < 2 and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.05)
    assert client.connect_count == 2
    assert session.task is not None and not session.task.done()
    assert state.registry.state_snapshots["loop-recovery"]["state"]["available"] is True


@pytest.mark.anyio
async def test_notification_queue_saturation_is_bounded_observable_and_reconciled(fake_clients) -> None:
    await state.apply_config(DeviceConfig(id="pressure", host="192.168.10.5"))
    session = state.sessions["pressure"]
    baseline = fake_clients[0].snapshot_count
    for sequence in range(state.MAX_NOTIFICATION_QUEUE + 1):
        session.notify("NotifyStatus", {"seq": sequence, "switch:0": {"apower": sequence}})

    assert session.queue.qsize() == 0
    assert session.queue_saturations == 1
    assert session.dropped_notifications == state.MAX_NOTIFICATION_QUEUE
    assert session.reconcile_requested.is_set()
    session.reconcile_requested.clear()
    await session.reconcile()
    assert fake_clients[0].snapshot_count == baseline + 1

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        diagnostics = (await client.get("/diagnostics")).json()
    encoded = json.dumps(diagnostics)
    assert '"saturations": 1' in encoded
    assert f'"dropped": {state.MAX_NOTIFICATION_QUEUE}' in encoded


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("failure_mode", "ambiguous", "message"),
    [
        ("write_timeout", True, "outcome is unknown"),
        ("read_timeout", True, "outcome is unknown"),
        ("postcondition", False, "did not reach"),
    ],
)
async def test_switch_write_failure_and_postcondition_matrix(
    fake_clients,
    failure_mode: str,
    ambiguous: bool,
    message: str,
) -> None:
    await state.apply_config(
        DeviceConfig(id="write", host="192.168.10.6", allowed_switches=[0])
    )
    client = fake_clients[0]
    if failure_mode == "write_timeout":
        client.fail_write = True
    elif failure_mode == "read_timeout":
        client.fail_snapshot = True
    else:
        client.preserve_write_state = True

    desired = not client.current.status["switch:0"]["output"]
    result = await state._set_switch(
        SimpleNamespace(config_id="write", args={"channel": 0, "on": desired})
    )
    assert result.status == "failed"
    assert message in str(result.error)
    assert (result.metadata or {}).get("delivery_status") == (
        "ambiguous" if ambiguous else None
    )
    assert client.writes == [(0, desired)]


@pytest.mark.anyio
async def test_unknown_switch_write_still_reads_state_without_retry(fake_clients) -> None:
    await state.apply_config(
        DeviceConfig(id="unknown-write", host="192.168.10.6", allowed_switches=[0])
    )
    client = fake_clients[0]
    client.fail_write = True
    baseline = client.snapshot_count
    # Even an observed matching state cannot prove delivery of the timed-out command.
    desired = client.current.status["switch:0"]["output"]
    result = await state._set_switch(
        SimpleNamespace(config_id="unknown-write", args={"channel": 0, "on": desired})
    )
    assert client.snapshot_count == baseline + 1
    assert client.writes == [(0, desired)]
    assert result.status == "failed" and result.retryable is False
    assert result.metadata["delivery_status"] == "ambiguous"
    assert state.registry.state_snapshots["unknown-write"]["state"]["stale"] is False


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure", [ConnectionClosed(), InvalidAuthError(), RpcCallError(503, "private-device-error")]
)
async def test_switch_protocol_errors_are_normalized(failure) -> None:
    client = AioShellyClient(DeviceConfig(id="rpc-failure", host="192.168.10.6"))
    calls = []

    async def fail_call(method, params, *, timeout):
        calls.append((method, params, timeout))
        raise failure

    client._rpc = SimpleNamespace(connected=True, call=fail_call)
    with pytest.raises(ShellyClientError) as raised:
        await client.set_switch(0, True)
    assert calls == [("Switch.Set", {"id": 0, "on": True}, 5)]
    assert "private-device-error" not in str(raised.value)


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["switch", "refresh", "state_refresh"])
async def test_failed_explicit_reads_mark_cached_state_stale(fake_clients, operation) -> None:
    await state.apply_config(
        DeviceConfig(id="failed-read", host="192.168.10.6", allowed_switches=[0])
    )
    session = state.sessions["failed-read"]
    before = state.registry.state_snapshots["failed-read"]["state"]
    fake_clients[0].fail_snapshot = True
    if operation == "switch":
        result = await state._set_switch(
            SimpleNamespace(config_id="failed-read", args={"channel": 0, "on": True})
        )
        assert result.status == "failed" and result.retryable is False
    elif operation == "refresh":
        result = await state._refresh(SimpleNamespace(config_id="failed-read"))
        assert result.status == "failed" and result.retryable is True
    else:
        with pytest.raises(RuntimeError, match="snapshot failed"):
            await state._refresh_all_state()

    cached = state.registry.state_snapshots["failed-read"]["state"]
    assert cached["available"] is False and cached["stale"] is True
    assert cached["sampled_at"] == before["sampled_at"]
    assert cached["components"] == before["components"]
    assert cached["reason"] == "reconciliation_failed"
    fake_clients[0].fail_snapshot = False
    await session.reconcile()
    recovered = state.registry.state_snapshots["failed-read"]["state"]
    assert recovered["available"] is True and recovered["stale"] is False


@pytest.mark.anyio
async def test_same_config_reconfigure_race_is_serialized(monkeypatch: pytest.MonkeyPatch) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    clients: list[FakeShellyClient] = []

    class GatedClient(FakeShellyClient):
        async def connect(self, callback) -> None:
            if not clients:
                raise AssertionError("client must be registered before connect")
            if self is clients[0]:
                entered.set()
                await release.wait()
            await super().connect(callback)

    def factory(config):
        client = GatedClient(config)
        clients.append(client)
        return client

    monkeypatch.setattr(state, "client_factory", factory)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **_kwargs: None)
    first = asyncio.create_task(
        state.apply_config(DeviceConfig(id="race", host="192.168.10.7", alias="first"))
    )
    await entered.wait()
    second = asyncio.create_task(
        state.apply_config(DeviceConfig(id="race", host="192.168.10.8", alias="second"))
    )
    await asyncio.sleep(0)
    assert len(clients) == 1
    release.set()
    await asyncio.gather(first, second)

    assert len(clients) == 2
    assert clients[0].closed is True
    assert state.sessions["race"].client is clients[1]
    assert state.registry.get("race")["alias"] == "second"


@pytest.mark.anyio
async def test_refresh_remove_and_switch_validation_failures(fake_clients) -> None:
    unknown = await state._refresh(SimpleNamespace(config_id="missing"))
    assert unknown.status == "failed" and unknown.retryable is False
    assert await state.remove_config("missing") is False

    await state.apply_config(DeviceConfig(id="validation", host="192.168.20.13"))
    request = lambda args: SimpleNamespace(config_id="validation", args=args)
    for args, expected in (
        ({"channel": True, "on": True}, "integer"),
        ({"channel": 0, "on": 1}, "boolean"),
        ({"channel": 0, "on": True}, "allowlisted"),
    ):
        result = await state._set_switch(request(args))
        assert expected in str(result.error)

    state.sessions["validation"].config.allowed_switches.append(31)
    unsupported = await state._set_switch(request({"channel": 31, "on": True}))
    assert "not supported" in str(unsupported.error)
    fake_clients[0].fail_snapshot = True
    refresh = await state._refresh(SimpleNamespace(config_id="validation"))
    assert refresh.status == "failed" and refresh.retryable is True


@pytest.mark.anyio
async def test_runtime_routes_deconfigure_contract_and_auth_edges(fake_clients, monkeypatch) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.get("/contract")).json()["version"] == "0.1.3"
        assert (await client.post("/deconfigure", json={})).json() == {
            "ok": False,
            "reason": "missing config_id",
        }
        await state.apply_config(DeviceConfig(id="remove", host="192.168.20.14"))
        removed = (await client.post("/deconfigure/remove")).json()
        assert removed["removed"] is True

    object.__setattr__(state.runtime.auth, "container_id", "only-id")
    object.__setattr__(state.runtime.auth, "internal_token", "")
    request = SimpleNamespace(headers={})
    with pytest.raises(Exception) as incomplete:
        authorize_runtime_request(request)
    assert incomplete.value.status_code == 503

    object.__setattr__(state.runtime.auth, "container_id", "")
    headers = build_runtime_headers(container_id="bootstrap", internal_token="token")
    scoped = SimpleNamespace(headers=headers)
    with pytest.raises(Exception) as mismatch:
        authorize_runtime_request(
            scoped,
            allow_bootstrap=True,
            payload_container_id="other",
        )
    assert mismatch.value.status_code == 401


def test_corrupt_action_ledger_fails_closed_then_supports_explicit_recovery(tmp_path: Path) -> None:
    ledger = tmp_path / "automation-actions.sqlite3"
    ledger.write_bytes(b"not-a-sqlite-database secret-canary")
    environment = {
        **os.environ,
        "PIPHI_AUTOMATION_LEDGER_PATH": str(ledger),
        "PYTHONPATH": str(PACKAGE_ROOT / "src"),
    }
    command = [sys.executable, "-c", "import piphi_network_shelly.state"]
    failed = subprocess.run(command, env=environment, text=True, capture_output=True, check=False)
    assert failed.returncode != 0
    assert "database" in failed.stderr.lower()
    assert "secret-canary" not in failed.stderr

    quarantined = ledger.with_suffix(".corrupt")
    ledger.replace(quarantined)
    recovered = subprocess.run(command, env=environment, text=True, capture_output=True, check=False)
    assert recovered.returncode == 0, recovered.stderr
    assert ledger.exists() and quarantined.read_bytes().startswith(b"not-a-sqlite")


@pytest.mark.anyio
async def test_diagnostics_state_and_events_redact_host_and_password(fake_clients) -> None:
    secret = "never-render-this-password"
    host = "192.168.10.9"
    await state.apply_config(DeviceConfig(id="redact", host=host, password=secret))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        payloads = [
            (await client.get("/diagnostics")).json(),
            (await client.get("/state")).json(),
            (await client.get("/events")).json(),
        ]
    encoded = json.dumps(payloads)
    assert secret not in encoded
    assert host not in encoded
    assert state.opaque_host(host) in encoded


async def _async_value(value):
    return value
