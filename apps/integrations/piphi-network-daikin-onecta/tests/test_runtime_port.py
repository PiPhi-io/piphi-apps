import asyncio
import json
import os
import runpy
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import uvicorn

from piphi_network_daikin_onecta.settings import runtime_port

ROOT = Path(__file__).resolve().parents[1]


def test_runtime_contract():
    manifest = json.loads((ROOT / "manifest.json").read_text())
    container = manifest["runtime"]["linux"]["container"]
    assert manifest["runtime_contract"] == {"version": 1, "port_binding": "core_allocated", "port_env": "PORT"}
    assert container["ports"] == [{"container": 4215, "protocol": "tcp"}]
    assert container["volumes"] == [
        {"host": "piphi-network-daikin-onecta-data", "container": "/app/data", "mode": "rw"}
    ]


def test_fresh_volume_inherits_runtime_user_ownership():
    image = (ROOT / "Dockerfile").read_text().rsplit("FROM ", 1)[1]
    setup, _ = image.split("USER 10001:10001")
    assert "WORKDIR /app" in setup
    assert "install -d -m 0700 -o 10001 -g 10001 /app/data" in setup


def test_command_replay_after_managed_replacement(tmp_path, monkeypatch):
    container = json.loads((ROOT / "manifest.json").read_text())["runtime"]["linux"]["container"]
    monkeypatch.delenv("PIPHI_AUTOMATION_LEDGER_PATH", raising=False)
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", "managed")
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "owned")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(map(str, [ROOT / "src", ROOT / "tests", *sys.path])))
    original, replacement = tmp_path / "original", tmp_path / "replacement"
    original.mkdir()
    replacement.mkdir()

    def dispatch(workdir):
        subprocess.run(
            [sys.executable, "-c", "import asyncio, test_runtime_slice as t; asyncio.run(t.dispatch_temperature())"],
            cwd=workdir, check=True, timeout=15, env={**os.environ, **container["environment"]},
        )
        return json.loads((workdir / "result.json").read_text())

    assert dispatch(original) == {"writes": 1, "replayed": False}
    # Only Core's declared volume survives a new container filesystem.
    for volume in container.get("volumes", []):
        relative = Path(volume["container"]).relative_to("/app")
        shutil.copytree(original / relative, replacement / relative)
    assert dispatch(replacement) == {"writes": 0, "replayed": True}


@pytest.mark.parametrize("mode,network,address", [
    ("managed", "host", "127.0.0.1"),
    ("managed", "bridge", "0.0.0.0"),
    ("standalone", "host", "0.0.0.0"),
])
def test_listener(monkeypatch, tmp_path, mode, network, address):
    monkeypatch.delenv("PIPHI_CONTAINER_ID", raising=False)
    monkeypatch.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(tmp_path / "actions.sqlite3"))
    if mode == "managed":
        monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
        monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    else:
        monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    assert runtime_port() == 4215
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", mode)
    monkeypatch.setenv("PIPHI_RUNTIME_NETWORK_MODE", network)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    monkeypatch.setenv("PORT", str(port))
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
