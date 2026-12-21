import asyncio
import json
import os
import runpy
import socket
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
import uvicorn

from piphi_network_steam.settings import runtime_port

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "src/manifest.json").read_text(encoding="utf-8"))


def test_allocated_port_contract(monkeypatch):
    monkeypatch.delenv("PORT", raising=False)
    assert runtime_port() == 8090
    assert MANIFEST["api"]["endpoints"]["config_sync"] == "/config/sync"
    assert MANIFEST["runtime_contract"] == {
        "version": 1, "port_binding": "core_allocated", "port_env": "PORT"
    }
    assert MANIFEST["runtime"]["linux"]["container"]["ports"] == [
        {"container": 8090, "protocol": "tcp"}
    ]
    assert "base_url" not in MANIFEST["api"]
    assert MANIFEST["api"]["endpoints"]["health"] == "/health"


@pytest.mark.parametrize("mode,network,address", [
    ("managed", "host", "127.0.0.1"),
    ("managed", "bridge", "0.0.0.0"),
    ("manual", "host", "0.0.0.0"),
])
def test_container_listener_and_probe(monkeypatch, tmp_path, mode, network, address):
    lines = (ROOT / "Dockerfile").read_text().splitlines()
    command = json.loads(next(line[4:] for line in lines if line.startswith("CMD ")))
    assert command[:2] == ["python", "-m"]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("piphi_network_steam.lifespan.startup_sync", AsyncMock())
    monkeypatch.delenv("PIPHI_CORE_BASE_URL", raising=False)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", mode)
    monkeypatch.setenv("PIPHI_RUNTIME_NETWORK_MODE", network)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src") + os.pathsep + os.getenv("PYTHONPATH", ""))
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    monkeypatch.setenv("PORT", str(port))
    listeners = []

    async def observe(server):
        listeners.extend(sock.getsockname() for item in server.servers for sock in item.sockets)
        probe = json.loads(next(line.strip()[4:] for line in lines if line.startswith("  CMD ")))
        await asyncio.to_thread(subprocess.run, [sys.executable, *probe[1:]], check=True, timeout=5)
        endpoints = MANIFEST["api"]["endpoints"]
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
            health = (await client.get(endpoints["health"])).raise_for_status().json()
            assert health["status"] == "ok" and health["integration"]["id"] == MANIFEST["id"]
            assert (await client.get(endpoints["state"])).status_code == 401
            client.headers["X-PiPhi-Integration-Token"] = "test-token"
            client.headers["X-Container-Id"] = "steam-container"
            for key in ("entities", "state", "events", "diagnostics", "ui_config"):
                assert (await client.get(endpoints[key])).status_code == 200

    monkeypatch.setattr(uvicorn.Server, "main_loop", observe)
    monkeypatch.delitem(sys.modules, command[2], raising=False)
    runpy.run_module(command[2], run_name="__main__")
    assert listeners == [(address, port)]
