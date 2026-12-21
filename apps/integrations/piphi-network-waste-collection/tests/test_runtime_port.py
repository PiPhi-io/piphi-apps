import asyncio
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import uvicorn

from piphi_network_waste_collection import main


@pytest.mark.parametrize("mode,network,host", [
    ("managed", "host", "127.0.0.1"),
    ("managed", "bridge", "0.0.0.0"),
    ("manual", "host", "0.0.0.0"),
])
def test_runtime_listener(monkeypatch, mode, network, host):
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        unused_tcp_port = reservation.getsockname()[1]
    monkeypatch.delenv("PIPHI_CONTAINER_ID", raising=False)
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", mode)
    monkeypatch.setenv("PIPHI_RUNTIME_NETWORK_MODE", network)
    monkeypatch.setenv("PORT", str(unused_tcp_port))
    startup = uvicorn.Server.startup
    addresses = []

    async def observe(server, sockets=None):
        await startup(server, sockets=sockets)
        addresses.extend(s.getsockname() for listener in server.servers for s in listener.sockets)
        dockerfile = Path(__file__).parents[1] / "Dockerfile"
        probe = json.loads(dockerfile.read_text().split("CMD ", 2)[1].strip())
        await asyncio.to_thread(
            subprocess.run, [sys.executable, *probe[probe.index("-c"):]],
            env={**os.environ, "NO_PROXY": "*", "PYTHONPATH": os.pathsep.join(sys.path)},
            check=True, timeout=8,
        )
        server.should_exit = True

    monkeypatch.setattr(uvicorn.Server, "startup", observe)
    main.main()
    assert addresses == [(host, unused_tcp_port)]


def test_private_port_and_standalone_default(monkeypatch):
    monkeypatch.delenv("PORT", raising=False)
    assert main.runtime_port() == 4205
    manifest = json.loads((Path(__file__).parents[1] / "manifest.json").read_text())
    assert manifest["runtime"]["linux"]["container"]["ports"] == [{"container": 4205}]
    assert manifest["runtime_contract"] == {
        "version": 1, "port_binding": "core_allocated", "port_env": "PORT",
    }
