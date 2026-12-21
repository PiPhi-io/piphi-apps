import asyncio
import importlib
import logging
import json
import runpy
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import uvicorn

from solar_edge.settings import runtime_port

ROOT = Path(__file__).resolve().parents[1]


def test_listener_disables_oauth_query_access_logging(monkeypatch):
    from solar_edge.main import main

    options = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: options.update(kwargs))
    main()
    assert options["access_log"] is False


def test_native_asgi_entrypoint_suppresses_callback_access_log():
    module, name = json.loads((ROOT / "native-build.json").read_text())["entrypoint"].split(":")
    app = getattr(importlib.import_module(module), name)
    # Native launches the ASGI object with its own logging defaults, without main().
    uvicorn.Config(app, access_log=True)
    logger = logging.getLogger("uvicorn.access")
    args = ("127.0.0.1", "GET", "/oauth/callback?code=synthetic&state=nonce", "1.1", 200)
    record = logger.makeRecord(logger.name, logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d', args, None)
    assert not logger.filter(record)


def test_allocated_port_contract():
    manifest = json.loads((ROOT / "manifest.json").read_text())
    assert manifest["runtime_contract"] == {"version": 1, "port_binding": "core_allocated", "port_env": "PORT"}
    assert manifest["runtime"]["linux"]["container"]["ports"] == [{"container": 8090, "protocol": "tcp"}]


def test_config_and_ledger_volume():
    container = json.loads((ROOT / "manifest.json").read_text())["runtime"]["linux"]["container"]
    assert container["volumes"] == [
        {"host": "piphi-solaredge-data", "container": "/var/lib/piphi", "mode": "rw"}
    ]


@pytest.mark.parametrize("mode,network,address", [
    ("managed", "host", "127.0.0.1"),
    ("managed", "bridge", "0.0.0.0"),
    ("standalone", "host", "0.0.0.0"),
])
def test_listener(monkeypatch, tmp_path, mode, network, address):
    monkeypatch.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(tmp_path / "actions.sqlite3"))
    monkeypatch.setenv("PIPHI_SOLAREDGE_CONFIG_STORE_PATH", str(tmp_path / "configs.json"))
    monkeypatch.delenv("PORT", raising=False)
    assert runtime_port() == 8090
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", mode)
    monkeypatch.setenv("PIPHI_RUNTIME_NETWORK_MODE", network)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    monkeypatch.setenv("PORT", str(port))
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    lines = (ROOT / "Dockerfile").read_text().splitlines()
    probe, command = [json.loads(line.strip()[4:]) for line in lines if line.strip().startswith("CMD ")]
    assert command[:2] == ["python", "-m"]
    listeners = []

    async def observe(server):
        listeners.extend(sock.getsockname() for listener in server.servers for sock in listener.sockets)
        await asyncio.to_thread(subprocess.run, [sys.executable, *probe[1:]], check=True, timeout=5)

    monkeypatch.setattr(uvicorn.Server, "main_loop", observe)
    monkeypatch.delitem(sys.modules, command[2], raising=False)
    runpy.run_module(command[2], run_name="__main__")
    assert listeners == [(address, port)]
