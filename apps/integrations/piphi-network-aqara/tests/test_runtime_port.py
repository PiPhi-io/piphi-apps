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

from piphi_network_aqara.settings import runtime_port

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "src/manifest.json").read_text())


def test_allocated_port_contract():
    assert MANIFEST["runtime_contract"] == {
        "version": 1, "port_binding": "core_allocated", "port_env": "PORT",
    }
    container = MANIFEST["runtime"]["linux"]["container"]
    assert container["ports"] == [{"container": 3671, "protocol": "tcp"}]
    assert MANIFEST["api"]["base_url"] == "http://127.0.0.1:3671"


def test_package_private_storage():
    container = MANIFEST["runtime"]["linux"]["container"]
    assert container["volumes"] == [{
        "host": "piphi-aqara-open-api-data", "container": "/var/lib/piphi/aqara", "mode": "rw",
    }]
    assert container["environment"]["PIPHI_AQARA_CONFIG_STORE"] == "/var/lib/piphi/aqara/configs.json"
    assert container["environment"]["PIPHI_AUTOMATION_LEDGER_PATH"] == "/var/lib/piphi/aqara/automation-actions.sqlite3"


def test_manual_default_and_invalid_allocations(monkeypatch):
    monkeypatch.delenv("PORT", raising=False)
    assert runtime_port() == 3671
    for invalid in ("", "bad", "-1", "0", "65536"):
        monkeypatch.setenv("PORT", invalid)
        with pytest.raises(ValueError):
            runtime_port()


@pytest.mark.parametrize("mode,network,address", [
    ("managed", "host", "127.0.0.1"),
    ("managed", "bridge", "0.0.0.0"),
    ("standalone", "host", "0.0.0.0"),
])
def test_real_listener_and_image_probe(monkeypatch, mode, network, address):
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    monkeypatch.setenv("PORT", str(port))
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", mode)
    monkeypatch.setenv("PIPHI_RUNTIME_NETWORK_MODE", network)
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-secret")
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "listener-fixture")
    monkeypatch.setenv("PIPHI_CORE_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "*")
    lines = (ROOT / "Dockerfile").read_text().splitlines()
    probe, command = [json.loads(line.strip()[4:]) for line in lines if line.strip().startswith("CMD ")]
    assert command[:2] == ["python", "-m"]
    observed = []

    async def observe(server):
        observed.extend(sock.getsockname() for listener in server.servers for sock in listener.sockets)
        if observed != [(address, port)]:
            return
        await asyncio.to_thread(subprocess.run, [sys.executable, *probe[1:]], check=True, timeout=6)
        if mode == "managed":
            mismatch = await asyncio.to_thread(
                subprocess.run, [sys.executable, *probe[1:]], timeout=6,
                env={**os.environ, "PIPHI_CONTAINER_ID": "other-runtime"},
            )
            assert mismatch.returncode != 0
        endpoints = MANIFEST["api"]["endpoints"]
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
            health = (await client.get(endpoints["health"])).raise_for_status().json()
            assert health["status"] == "ok" and health["integration"]["id"] == "aqara-open-api"
            assert health["runtime"]["container_id"] == "listener-fixture"
            assert (await client.get(endpoints["state"])).status_code == 401
            client.headers["X-PiPhi-Integration-Token"] = "runtime-secret"
            for key in ("entities", "state", "events", "diagnostics", "ui_config"):
                assert (await client.get(endpoints[key])).status_code == 200
            for key in ("discover", "config", "command", "config_sync", "deconfigure"):
                assert (await client.post(endpoints[key], json={})).status_code in (400, 422)

    monkeypatch.setattr(uvicorn.Server, "main_loop", observe)
    monkeypatch.setattr(uvicorn.Config, "configure_logging", lambda self: None)
    monkeypatch.delitem(sys.modules, command[2], raising=False)
    runpy.run_module(command[2], run_name="__main__")
    assert observed == [(address, port)]
