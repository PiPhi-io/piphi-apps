from __future__ import annotations

import asyncio
import socket
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import FakeClient, load_device
from fastapi import HTTPException
from piphi_runtime_kit_python import IntegrationDiscoveryRequest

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

        async def disconnect(self) -> None:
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


@pytest.mark.anyio
async def test_discovery_probe_and_route(monkeypatch) -> None:
    device = load_device("rgb")

    class Client:
        def __init__(self, host: str) -> None:
            self.host = host

        async def update(self):
            if self.host.endswith("22"):
                raise OSError("offline")
            return device

    monkeypatch.setattr(discovery, "SafeWLEDClient", Client)
    result = await discovery._probe("192.168.1.21")
    assert result is not None
    assert result["identity"] == {"mac": "aabbccddeeff"}
    assert await discovery._probe("192.168.1.22") is None

    async def probe(host: str):
        return {"id": host} if host.endswith("21") else None

    monkeypatch.setattr(discovery, "_probe", probe)
    payload = IntegrationDiscoveryRequest(inputs={"host": "192.168.1.21"})
    response = await discovery.discover(payload)
    assert response.model_dump()["devices"] == [{"id": "192.168.1.21"}]
    assert await discovery.ui_config()


@pytest.mark.anyio
async def test_event_telemetry_and_deconfigure_edge_routes(fake_client, monkeypatch) -> None:
    assert (await telemetry_example(SimpleNamespace())).get("reason") == "no configured devices"
    assert await deconfigure({}) == {"ok": False, "reason": "missing config_id"}
    assert (await event_example()).model_dump()["event"]["event_type"] == "runtime.event"
    assert (await events()).model_dump()["events"]

    host = "192.168.1.23"
    FakeClient.devices[host] = load_device("rgb")
    await state.apply_config(DeviceConfig(id="routes", host=host, poll_interval_seconds=900))
    monkeypatch.setattr(state, "schedule_event_delivery", lambda **_kwargs: _done_task())
    try:
        response = await device_event_example("routes")
        assert response.model_dump()["event"]["event_type"] == "runtime.device.checked"
        with pytest.raises(HTTPException) as error:
            await device_event_example("missing")
        assert error.value.status_code == 404
    finally:
        await state.remove_config("routes")


@pytest.mark.anyio
async def test_startup_sync_and_lifespan_cleanup(monkeypatch) -> None:
    restored: list[str] = []
    stopped: list[str] = []
    snapshot = SimpleNamespace(
        configs=[{"id": "restored", "host": "192.168.1.24", "poll_interval_seconds": 900}]
    )

    async def restore_state() -> None:
        restored.append("state")

    async def apply(config: DeviceConfig, **_kwargs: Any) -> None:
        restored.append(str(config.id))

    async def rehydrate(**kwargs: Any) -> None:
        await kwargs["apply_snapshot"](snapshot)

    monkeypatch.setattr(lifecycle, "restore_runtime_state", restore_state)
    monkeypatch.setattr(lifecycle, "apply_config", apply)
    monkeypatch.setattr(lifecycle, "rehydrate_runtime_configs", rehydrate)
    await lifecycle.startup_sync(SimpleNamespace(), SimpleNamespace())
    assert restored == ["state", "restored"]

    @asynccontextmanager
    async def runtime_context(*_args: Any, **_kwargs: Any):
        yield

    async def stop(entry: dict[str, Any]) -> None:
        stopped.append(entry["config_id"])

    monkeypatch.setattr(lifecycle, "runtime_lifespan", runtime_context)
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
