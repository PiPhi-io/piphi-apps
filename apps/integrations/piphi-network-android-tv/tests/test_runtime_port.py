import asyncio
import json
import os
import runpy
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))


def test_credentials_and_ledger_share_writable_named_storage():
    container = MANIFEST["runtime"]["linux"]["container"]
    assert container["volumes"] == [
        {"host": "piphi-android-tv-data", "container": "/app/data", "mode": "rw"}
    ]
    env = container["environment"]
    assert env["PIPHI_ANDROID_TV_CREDENTIAL_DIR"] == "/app/data/android-tv-credentials"
    assert env["PIPHI_AUTOMATION_LEDGER_PATH"] == "/app/data/automation-actions.sqlite3"


def test_allocated_port_contract(monkeypatch):
    from piphi_network_android_tv.settings import runtime_port

    monkeypatch.delenv("PORT", raising=False)
    assert runtime_port() == 4220
    assert MANIFEST["runtime_contract"] == {
        "version": 1, "port_binding": "core_allocated", "port_env": "PORT"
    }
    assert MANIFEST["runtime"]["linux"]["container"]["ports"] == [
        {"container": 4220, "protocol": "tcp"}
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
    probe = json.loads(next(line.strip()[4:] for line in lines if line.startswith("  CMD ")))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(tmp_path / "actions.sqlite3"))
    monkeypatch.setenv("PIPHI_ANDROID_TV_CREDENTIAL_DIR", str(tmp_path / "credentials"))
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "test-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    monkeypatch.setenv("PIPHI_CORE_BASE_URL", "http://127.0.0.1:1")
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
        await asyncio.to_thread(subprocess.run, [sys.executable, *probe[1:]], check=True, timeout=5)
        endpoints = MANIFEST["api"]["endpoints"]
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
            health = (await client.get(endpoints["health"])).raise_for_status().json()
            assert health["status"] == "ok" and health["integration"]["id"] == MANIFEST["id"]
            assert (await client.get(endpoints["state"])).status_code == 401
            client.headers["X-Container-Id"] = "test-container"
            client.headers["X-PiPhi-Integration-Token"] = "test-token"
            for key in ("entities", "state", "events", "diagnostics", "ui_config"):
                assert (await client.get(endpoints[key])).status_code == 200

    monkeypatch.setattr(uvicorn.Server, "main_loop", observe)
    monkeypatch.delitem(sys.modules, command[2], raising=False)
    runpy.run_module(command[2], run_name="__main__")
    assert listeners == [(address, port)]
