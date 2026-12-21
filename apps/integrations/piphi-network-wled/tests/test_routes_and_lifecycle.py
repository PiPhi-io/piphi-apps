from __future__ import annotations

import asyncio
import json
import socket
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from conftest import FakeClient, load_device
from piphi_runtime_kit_python import IntegrationDiscoveryRequest
from wled import WLEDConnectionError, WLEDError

from piphi_network_wled import lifecycle, state
from piphi_network_wled.persistence import load_state
from piphi_network_wled.routes import discovery
from piphi_network_wled.routes.config import deconfigure
from piphi_network_wled.routes.events import device_event_example, event_example, events
from piphi_network_wled.routes.telemetry import telemetry_example
from piphi_network_wled.schemas import DeviceConfig
from piphi_network_wled.wled_client import SafeWLEDClient, normalize_mac, resolve_local


def test_mac_and_persistence_reject_malformed_inputs(tmp_path, monkeypatch) -> None:
    with pytest.raises(ValueError, match="invalid hardware MAC"):
        normalize_mac("not-a-mac")
    snapshot = tmp_path / "state.json"
    monkeypatch.setenv("PIPHI_STATE_SNAPSHOT_PATH", str(snapshot))
    snapshot.write_text("[]", encoding="utf-8")
    with pytest.raises(TypeError, match="invalid persisted state"):
        load_state()


@pytest.mark.anyio
async def test_resolve_local_ip_and_dns(monkeypatch) -> None:
    assert await resolve_local("192.168.1.10") == {"192.168.1.10"}

    class Loop:
        async def getaddrinfo(self, *_args: Any, **_kwargs: Any):
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.11", 80)),
                (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1", 80, 0, 2)),
            ]

    monkeypatch.setattr(asyncio, "get_running_loop", lambda: Loop())
    assert await resolve_local("lamp.local") == {"192.168.1.11", "fe80::1"}


@pytest.mark.anyio
async def test_safe_client_replaces_client_when_pinned_address_changes(monkeypatch) -> None:
    addresses = iter([{"192.168.1.10"}, {"192.168.1.11"}])

    async def resolver(_host: str) -> set[str]:
        return next(addresses)

    created: list[Any] = []

    class Upstream:
        def __init__(self, address: str, **_kwargs: Any) -> None:
            self.address = address
            self.disconnected = False
            created.append(self)

        async def close(self) -> None:
            self.disconnected = True

    monkeypatch.setattr("piphi_network_wled.wled_client.WLED", Upstream)
    client = SafeWLEDClient("lamp.local", resolver=resolver)
    assert (await client._get_client()).address == "192.168.1.10"
    assert (await client._get_client()).address == "192.168.1.11"
    assert created[0].disconnected is True


def test_discovery_listener_and_browse_cleanup(monkeypatch) -> None:
    listener = discovery._Listener()

    class ZC:
        closed = False

        def get_service_info(self, _service_type: str, name: str, timeout: int):
            assert timeout == 1000
            return (
                None
                if name == "missing"
                else SimpleNamespace(parsed_scoped_addresses=lambda: ["192.168.1.20"])
            )

        def close(self) -> None:
            self.closed = True

    zc = ZC()
    listener.add_service(zc, discovery.SERVICE, "missing")
    listener.update_service(zc, discovery.SERVICE, "lamp")
    listener.remove_service(zc, discovery.SERVICE, "lamp")
    assert listener.hosts == {"192.168.1.20"}

    class Browser:
        cancelled = False

        def __init__(self, _zc: Any, _service: str, target: Any) -> None:
            target.hosts.update(str(index) for index in range(40))

        def cancel(self) -> None:
            self.cancelled = True

    browser: Browser | None = None

    def browser_factory(*args: Any) -> Browser:
        nonlocal browser
        browser = Browser(*args)
        return browser

    monkeypatch.setattr(discovery, "Zeroconf", lambda: zc)
    monkeypatch.setattr(discovery, "ServiceBrowser", browser_factory)
    monkeypatch.setattr("time.sleep", lambda _delay: None)
    assert len(discovery._browse()) == 32
    assert browser is not None and browser.cancelled is True
    assert zc.closed is True


@pytest.mark.parametrize("stage", ["create", "cancel"])
def test_discovery_closes_zeroconf_on_browser_error(monkeypatch, stage) -> None:
    zc = Mock()
    factory = Mock()
    failing_call = factory if stage == "create" else factory.return_value.cancel
    failing_call.side_effect = RuntimeError(stage)
    monkeypatch.setattr(discovery, "Zeroconf", lambda: zc)
    monkeypatch.setattr(discovery, "ServiceBrowser", factory)
    monkeypatch.setattr("time.sleep", lambda _delay: None)
    with pytest.raises(RuntimeError, match=stage):
        discovery._browse()
    zc.close.assert_called_once_with()


@pytest.mark.anyio
async def test_discovery_isolates_failed_peers_and_closes_every_probe(monkeypatch) -> None:
    clients = {
        "192.168.1.21": AsyncMock(update=AsyncMock(return_value=load_device("rgb"))),
        "192.168.1.22": AsyncMock(update=AsyncMock(side_effect=OSError("offline"))),
        "192.168.1.23": AsyncMock(update=AsyncMock(side_effect=WLEDConnectionError("refused"))),
        "192.168.1.24": AsyncMock(update=AsyncMock(side_effect=WLEDError("redirect refused"))),
    }
    monkeypatch.setattr(discovery, "_browse", lambda: set(clients))
    monkeypatch.setattr(discovery, "SafeWLEDClient", clients.__getitem__)
    response = await discovery.discover()
    device, = response.model_dump()["devices"]
    assert device["host"] == "192.168.1.21"
    assert device["identity"] == {"mac": "aabbccddeeff"}
    for client in clients.values():
        client.close.assert_awaited_once_with()


@pytest.mark.anyio
async def test_discovery_probe_and_route(monkeypatch) -> None:
    client = AsyncMock()
    client.update.return_value = load_device("rgb")
    monkeypatch.setattr(discovery, "SafeWLEDClient", lambda host: client)
    payload = IntegrationDiscoveryRequest(inputs={"host": "192.168.1.21"})
    response = await discovery.discover(payload)
    device, = response.model_dump()["devices"]
    assert device["host"] == "192.168.1.21"
    client.close.assert_awaited_once_with()
    assert await discovery.ui_config()


@pytest.mark.anyio
async def test_discovery_cancel_closes_inflight_probe_and_propagates(monkeypatch) -> None:
    started = asyncio.Event()

    async def pending():
        started.set()
        await asyncio.Future()

    client = AsyncMock()
    client.update.side_effect = pending
    client.close.side_effect = WLEDError("connection already lost")
    monkeypatch.setattr(discovery, "SafeWLEDClient", lambda host: client)
    task = asyncio.create_task(discovery._probe("192.168.1.21"))
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    client.close.assert_awaited_once_with()


@pytest.mark.anyio
async def test_event_telemetry_and_deconfigure_edge_routes(fake_client, monkeypatch) -> None:
    assert (await telemetry_example())["ok"] is False
    assert await deconfigure({}) == {"ok": False, "reason": "missing config_id"}
    before = (await events()).model_dump()["events"]
    response = await event_example()
    assert response.status_code == 410
    assert json.loads(response.body)["ok"] is False
    assert (await events()).model_dump()["events"] == before

    host = "192.168.1.23"
    FakeClient.devices[host] = load_device("rgb")
    await state.apply_config(DeviceConfig(id="routes", host=host, poll_interval_seconds=900))
    monkeypatch.setattr(state, "schedule_event_delivery", lambda **_kwargs: _done_task())
    try:
        before = (await events()).model_dump()["events"]
        for config_id in ("routes", "missing"):
            response = await device_event_example(config_id)
            assert response.status_code == 410
            assert json.loads(response.body)["ok"] is False
            assert (await events()).model_dump()["events"] == before
    finally:
        await state.remove_config("routes")


@pytest.mark.anyio
async def test_startup_sync_and_lifespan_cleanup(monkeypatch) -> None:
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "wled-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    monkeypatch.setattr(state.runtime.auth, "container_id", "")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "")
    restored: list[str] = []
    stopped: list[str] = []

    async def restore_state() -> None:
        restored.append("state")

    async def apply(config: DeviceConfig, **_kwargs: Any) -> None:
        assert config.container_id == "wled-container"
        restored.append(str(config.id))

    def core(request):
        assert request.headers["X-Container-Id"] == request.url.params["container_id"] == "wled-container"
        assert request.headers["X-PiPhi-Integration-Token"] == "test-token"
        return httpx.Response(200, json=[
            {"config_data": {"id": "invalid", "host": ""}},
            {"config_data": {"id": "restored", "host": "192.168.1.24", "poll_interval_seconds": 900}},
        ])

    monkeypatch.setattr(lifecycle, "restore_runtime_state", restore_state)
    monkeypatch.setattr(lifecycle, "apply_config", apply)
    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        await lifecycle.startup_sync(state.runtime, client)
    assert restored == ["state", "restored"]

    async def stop(entry: dict[str, Any]) -> None:
        stopped.append(entry["config_id"])

    monkeypatch.setattr(lifecycle, "fetch_core_configs", AsyncMock(return_value=None))
    monkeypatch.setattr(state, "_stop_tasks", stop)
    state.registry.set("cleanup", {"config_id": "cleanup"})
    context = lifecycle.lifespan(SimpleNamespace())
    await context.__aenter__()
    await context.__aexit__(None, None, None)
    state.registry.remove("cleanup")
    assert stopped == ["cleanup"]


def _done_task() -> asyncio.Task[None]:
    async def done() -> None:
        return None

    return asyncio.create_task(done())
