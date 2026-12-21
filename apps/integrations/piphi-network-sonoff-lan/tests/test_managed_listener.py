import asyncio
import json
import socket
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import uvicorn

from piphi_network_sonoff_lan import main

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "mode,network,port,expected",
    [
        ("manual", "host", None, 4202),
        ("managed", "bridge", "51234", 51234),
        ("managed", "", "51235", 51235),
        ("", "", "invalid", 4202),
    ],
)
def test_non_host_startup(monkeypatch, mode, network, port, expected):
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", mode)
    monkeypatch.setenv("PIPHI_RUNTIME_NETWORK_MODE", network)
    if port is None:
        monkeypatch.delenv("PORT", raising=False)
    else:
        monkeypatch.setenv("PORT", port)
    with patch.object(uvicorn, "run") as run:
        main.main()
    assert run.call_args.kwargs["host"] == "0.0.0.0"
    assert run.call_args.kwargs["port"] == expected


def test_managed_listener_and_image_health(monkeypatch):
    monkeypatch.delenv("PIPHI_CONTAINER_ID", raising=False)
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", "managed")
    monkeypatch.setenv("PIPHI_RUNTIME_NETWORK_MODE", "host")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setenv("PORT", str(port))
    startup = uvicorn.Server.startup
    dockerfile = (ROOT / "Dockerfile").read_text()
    addresses = []

    async def observe(server, sockets=None):
        await startup(server, sockets=sockets)
        server.should_exit = True
        addresses.extend(s.getsockname() for listener in server.servers for s in listener.sockets)
        assert addresses == [("127.0.0.1", port)]
        command = dockerfile.split('CMD python -c "')[1].split('"')[0]
        await asyncio.to_thread(
            subprocess.run, [sys.executable, "-c", command], check=True, timeout=8
        )

    monkeypatch.setattr(uvicorn.Server, "startup", observe)
    main.main()
    assert addresses
    assert json.loads(dockerfile.split("\nCMD ")[-1]) == ["python", "-m", main.__name__]


def test_core_allocates_http_port():
    manifest = json.loads((ROOT / "manifest.json").read_text())
    assert manifest["runtime"]["linux"]["container"]["ports"] == [{"container": 4202}]
    assert manifest["runtime_contract"] == {
        "version": 1,
        "port_binding": "core_allocated",
        "port_env": "PORT",
    }
