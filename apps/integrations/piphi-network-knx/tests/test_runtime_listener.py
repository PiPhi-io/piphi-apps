import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
import uvicorn

from piphi_network_knx import lifecycle, main


@pytest.mark.parametrize("mode,network,address", [
    ("managed", "host", "127.0.0.1"),
    ("managed", "bridge", "0.0.0.0"),
    ("managed", "", "0.0.0.0"),
    ("standalone", "host", "0.0.0.0"),
])
def test_runtime_listener(monkeypatch, mode, network, address, tmp_path):
    monkeypatch.setattr(lifecycle.manager, "persistence_path", tmp_path / "knx.json")
    monkeypatch.setattr(lifecycle, "rehydrate_runtime_configs", AsyncMock())
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", mode)
    monkeypatch.setenv("PIPHI_RUNTIME_NETWORK_MODE", network)
    monkeypatch.delenv("PORT", raising=False)
    assert main.runtime_port() == 4223
    monkeypatch.setenv("PORT", "0")
    startup = uvicorn.Server.startup
    observed = []

    async def probe(server, sockets=None):
        await startup(server, sockets=sockets)
        try:
            host, port = server.servers[0].sockets[0].getsockname()
            if mode == "managed" and network == "host":
                root = Path(__file__).parents[1]
                probe_line = next(line for line in (root / "Dockerfile").read_text().splitlines()
                                  if line.strip().startswith('CMD ["python", "-c"'))
                command = json.loads(probe_line.strip().removeprefix("CMD "))
                await asyncio.to_thread(
                    subprocess.run, [sys.executable, *command[1:]], check=True, timeout=10,
                    env={
                        **os.environ, "PORT": str(port),
                        "PYTHONPATH": str(root / "src"), "NO_PROXY": "*",
                    },
                )
            async with httpx.AsyncClient(trust_env=False) as client:
                response = await client.get(f"http://127.0.0.1:{port}/ready")
            observed.append((host, server.config.port, response.status_code))
        finally:
            server.should_exit = True

    monkeypatch.setattr(uvicorn.Server, "startup", probe)
    main.main()
    assert observed == [(address, 0, 200)]


def test_container_startup():
    dockerfile = (Path(__file__).parents[1] / "Dockerfile").read_text()
    assert json.loads(dockerfile.splitlines()[-1].removeprefix("CMD ")) == [
        "python", "-m", "piphi_network_knx.main"
    ]


def test_core_allocates_http_port_without_moving_state():
    manifest = json.loads((Path(__file__).parents[1] / "manifest.json").read_text())
    container = manifest["runtime"]["linux"]["container"]
    assert manifest.get("runtime_contract") == {
        "version": 1, "port_binding": "core_allocated", "port_env": "PORT",
    }
    assert container["ports"] == [{"container": 4223, "protocol": "tcp"}]
    assert container["volumes"] == [
        {"host": "/var/lib/piphi/knx", "container": "/app/data", "mode": "rw"}
    ]
