from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from piphi_network_nut.lifecycle import lifespan, startup_sync
from piphi_network_nut.protocol import NUTAuthenticationError, NUTProtocolError
from piphi_network_nut.routes import config as config_routes
from piphi_network_nut.routes import runtime as runtime_routes
from piphi_network_nut.schemas import DeviceConfig
from piphi_network_nut.security import UnsafeAddressError
from piphi_network_nut.settings import DEFAULT_PORT, runtime_port


def empty_request() -> Request:
    return Request({"type": "http", "method": "POST", "path": "/config", "headers": []})


@pytest.mark.asyncio
async def test_config_route_success_and_failure_classification(monkeypatch) -> None:
    config = DeviceConfig(id="nut", config_id="nut", container_id="container", device_id="nut", host="upsd.lan")
    monkeypatch.setattr(config_routes, "sync_runtime_auth_from_fastapi_payload", lambda *_args, **_kwargs: None)

    async def succeeds(_config): return None
    monkeypatch.setattr(config_routes, "apply_config", succeeds)
    response = await config_routes.configure(config, empty_request())
    assert response.status == "configured"

    for error, expected_status in [
        (NUTAuthenticationError("denied"), 401),
        (UnsafeAddressError("public"), 400),
        (NUTProtocolError("bad framing"), 502),
        (OSError("offline"), 502),
    ]:
        async def fails(_config, failure=error): raise failure
        monkeypatch.setattr(config_routes, "apply_config", fails)
        with pytest.raises(HTTPException) as raised:
            await config_routes.configure(config, empty_request())
        assert raised.value.status_code == expected_status


@pytest.mark.asyncio
async def test_deconfigure_routes_are_deterministic(monkeypatch) -> None:
    assert await config_routes.deconfigure({}) == {"ok": False, "reason": "missing config_id"}
    removed = []
    async def remove(config_id): removed.append(config_id); return config_id == "present"
    monkeypatch.setattr(config_routes, "remove_config", remove)
    result = await config_routes.deconfigure({"configId": "present"})
    assert result.status == "deconfigured" and result.removed is True and removed == ["present"]
    result = await config_routes.deconfigure_by_path("absent")
    assert result.status == "deconfigured" and result.removed is False


@pytest.mark.asyncio
async def test_runtime_state_receipt_and_error_mapping(monkeypatch) -> None:
    async def response(**_kwargs): return {"states": []}
    monkeypatch.setattr(runtime_routes.starter.state, "response", response)
    expected_count = len(runtime_routes.registry.ids())
    value = await runtime_routes.state(refresh=True, refresh_request_id="request")
    assert value["summary"]["active_config_count"] == expected_count
    assert (await runtime_routes.contract())["integration_id"] == "piphi-network-nut"

    async def invalid(**_kwargs): raise ValueError("bad receipt")
    monkeypatch.setattr(runtime_routes.starter.state, "response", invalid)
    with pytest.raises(HTTPException) as raised:
        await runtime_routes.state()
    assert raised.value.status_code == 400


def test_runtime_port_validation(monkeypatch) -> None:
    monkeypatch.delenv("PORT", raising=False)
    assert runtime_port() == DEFAULT_PORT
    monkeypatch.setenv("PORT", "49152")
    assert runtime_port() == 49152
    for value in ("zero", "0", "65536"):
        monkeypatch.setenv("PORT", value)
        with pytest.raises(ValueError, match="between 1 and 65535"):
            runtime_port()


@pytest.mark.asyncio
async def test_lifespan_always_closes_service(monkeypatch) -> None:
    calls = []
    @asynccontextmanager
    async def fake_runtime_lifespan(*_args, **_kwargs):
        calls.append("start")
        yield
        calls.append("stop")
    async def close(): calls.append("close")
    monkeypatch.setattr("piphi_network_nut.lifecycle.runtime_lifespan", fake_runtime_lifespan)
    monkeypatch.setattr("piphi_network_nut.lifecycle.nut_service.close", close)
    assert await startup_sync(None, None) is None
    async with lifespan(None):
        calls.append("body")
    assert calls == ["start", "body", "close", "stop"]
