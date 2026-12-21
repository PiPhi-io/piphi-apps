import asyncio
import json
import runpy
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import uvicorn

from piphi_network_mikrotik_router.settings import runtime_port

ROOT = Path(__file__).resolve().parents[1]


def test_allocated_port_and_replacement_mount():
    manifest = json.loads((ROOT / "manifest.json").read_text())
    container = manifest["runtime"]["linux"]["container"]
    assert manifest.get("runtime_contract") == {
        "version": 1, "port_binding": "core_allocated", "port_env": "PORT"
    }
    assert container["ports"] == [{"container": 4218, "protocol": "tcp"}]
    assert container["volumes"] == [
        {"host": "/var/lib/piphi/mikrotik", "container": "/data/piphi", "mode": "rw"}
    ]


@pytest.mark.parametrize("mode,network,address", [
    ("managed", "host", "127.0.0.1"),
    ("managed", "bridge", "0.0.0.0"),
    ("standalone", "host", "0.0.0.0"),
])
def test_listener_and_container_health(monkeypatch, tmp_path, mode, network, address):
    monkeypatch.delenv("PORT", raising=False)
    assert runtime_port() == 4218
    monkeypatch.delenv("PIPHI_CORE_BASE_URL", raising=False)
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    monkeypatch.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(tmp_path / "ledger.sqlite3"))
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", mode)
    monkeypatch.setenv("PIPHI_RUNTIME_NETWORK_MODE", network)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    monkeypatch.setenv("PORT", str(port))
    lines = (ROOT / "Dockerfile").read_text().splitlines()
    assert json.loads(lines[-1][4:]) == ["python", "-m", "piphi_network_mikrotik_router.main"]
    probe = json.loads(next(line.strip()[4:] for line in lines if line.startswith("  CMD ")))
    assert probe[:2] == ["python", "-c"]
    listeners = []

    async def observe(server):
        listeners.extend(sock.getsockname() for s in server.servers for sock in s.sockets)
        await asyncio.to_thread(subprocess.run, [sys.executable, *probe[1:]], check=True, timeout=8)

    monkeypatch.setattr(uvicorn.Server, "main_loop", observe)
    monkeypatch.delitem(sys.modules, "piphi_network_mikrotik_router.main", raising=False)
    runpy.run_module("piphi_network_mikrotik_router.main", run_name="__main__")
    assert listeners == [(address, port)]
