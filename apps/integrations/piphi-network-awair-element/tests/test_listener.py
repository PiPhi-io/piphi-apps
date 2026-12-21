import asyncio
import socket

import httpx
import pytest
import uvicorn

from com_piphi_await_element import app as service


@pytest.mark.asyncio
async def test_managed_health_on_allocated_loopback_port(monkeypatch):
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    monkeypatch.setenv("PORT", str(port))
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", "managed")
    monkeypatch.setenv("PIPHI_RUNTIME_NETWORK_MODE", "host")
    host, allocated = service.container_address()
    assert (host, allocated) == ("127.0.0.1", port)
    # Disable lifespan to avoid mDNS and Core sync.
    server = uvicorn.Server(uvicorn.Config(service.app, host=host, port=allocated, lifespan="off"))
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(5):
            while not server.started:
                await asyncio.sleep(0.01)
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.get(f"http://127.0.0.1:{port}/health")
        assert response.status_code == 200
        assert response.json()["metadata"]["devices_configured"] == 0
    finally:
        server.should_exit = True
        await task


@pytest.mark.parametrize("mode,network", [("managed", "bridge"), ("manual", "host")])
def test_container_remains_reachable(monkeypatch, mode, network):
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", mode)
    monkeypatch.setenv("PIPHI_RUNTIME_NETWORK_MODE", network)
    monkeypatch.delenv("PORT", raising=False)
    assert service.container_address() == ("0.0.0.0", 3665)


@pytest.mark.parametrize("value", ["0", "65536", "bad"])
def test_invalid_allocated_port_never_falls_back(monkeypatch, value):
    monkeypatch.setenv("PORT", value)
    with pytest.raises(ValueError):
        service.container_address()
