import asyncio
import json
import runpy
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import uvicorn

from piphi_network_huawei_solar.settings import runtime_port
from piphi_network_huawei_solar.sun2000 import local_endpoint

ROOT = Path(__file__).resolve().parents[1]


def test_runtime_contract():
    manifest = json.loads((ROOT / "manifest.json").read_text())
    container = manifest["runtime"]["linux"]["container"]
    assert manifest["runtime_contract"] == {"version": 1, "port_binding": "core_allocated", "port_env": "PORT"}
    assert container["ports"] == [{"container": 4213, "protocol": "tcp"}]


@pytest.mark.parametrize("mode,network,address", [
    ("managed", "host", "127.0.0.1"),
    ("managed", "bridge", "0.0.0.0"),
    ("standalone", "host", "0.0.0.0"),
])
def test_listener(monkeypatch, tmp_path, mode, network, address):
    monkeypatch.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(tmp_path / "actions.sqlite3"))
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    assert runtime_port() == 4213
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", mode)
    monkeypatch.setenv("PIPHI_RUNTIME_NETWORK_MODE", network)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    monkeypatch.setenv("PORT", str(port))
    assert local_endpoint("solar.local") == ("solar.local", 502)
    assert local_endpoint("solar.local:6607") == ("solar.local", 6607)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    lines = (ROOT / "Dockerfile").read_text().splitlines()
    command = json.loads(lines[-1][4:])
    assert command[:2] == ["python", "-m"]
    probe = json.loads(lines[-2].strip()[4:])
    listeners = []

    async def observe(server):
        listeners.extend(sock.getsockname() for listener in server.servers for sock in listener.sockets)
        await asyncio.to_thread(subprocess.run, [sys.executable, *probe[1:]], check=True, timeout=5)

    monkeypatch.setattr(uvicorn.Server, "main_loop", observe)
    monkeypatch.delitem(sys.modules, command[2], raising=False)
    runpy.run_module(command[2], run_name="__main__")
    assert listeners == [(address, port)]
