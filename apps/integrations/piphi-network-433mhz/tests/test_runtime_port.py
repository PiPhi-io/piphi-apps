import json
import os
import socket
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "mode,network,host,fallback",
    [
        ("managed", "host", "127.0.0.1", False),
        ("managed", "bridge", "0.0.0.0", False),
        ("manual", "host", "0.0.0.0", False),
        ("managed", "host", "127.0.0.1", True),
    ],
)
def test_container_listener_and_healthcheck(tmp_path, mode, network, host, fallback):
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PIPHI_", "RTL433_", "MQTT_")) and key != "PORT"
    }
    env.update(
        PYTHONPATH=str(ROOT / "src"),
        PIPHI_RUNTIME_MODE=mode,
        PIPHI_RUNTIME_NETWORK_MODE=network,
        PIPHI_AUTOMATION_LEDGER_PATH=str(tmp_path / "ledger.sqlite3"),
        RTL433_DISCOVERY_CACHE_PATH=str(tmp_path / "discovery.json"),
        RTL433_MQTT_ENABLED="false",
        NO_PROXY="*",
    )
    port = 8090
    if not fallback:
        with socket.socket() as reservation:
            reservation.bind((host, 0))
            port = reservation.getsockname()[1]
        env["PORT"] = str(port)
    probe, command = [
        json.loads(line.strip()[4:])
        for line in (ROOT / "Dockerfile").read_text().splitlines()
        if line.strip().startswith("CMD ")
    ]
    assert command[0] == probe[0] == "python"
    startup_log = tmp_path / "startup.log"
    with startup_log.open("w") as log:
        process = subprocess.Popen(
            [sys.executable, *command[1:]], env=env, cwd=tmp_path, stderr=log
        )
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and process.poll() is None:
                if "Uvicorn running on" in startup_log.read_text():
                    break
                time.sleep(0.05)
            else:
                pytest.fail(
                    f"Uvicorn startup failed (exit={process.poll()}): {startup_log.read_text()!r}"
                )
            assert f"Uvicorn running on http://{host}:{port} " in startup_log.read_text()
            connection = HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                connection.request("GET", "/health")
                response = connection.getresponse()
                assert response.status == 200
                assert json.load(response) == {"status": "ok"}
            finally:
                connection.close()
            subprocess.run([sys.executable, *probe[1:]], env=env, check=True, timeout=5)
        finally:
            process.terminate()
            process.wait(timeout=5)
