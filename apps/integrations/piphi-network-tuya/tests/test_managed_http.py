import json
import os
import socket
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

import httpx
import pytest


def test_durable_volume():
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "src/manifest.json").read_text())
    assert manifest["runtime"]["linux"]["container"]["volumes"] == [
        {"host": "piphi-network-tuya-data", "container": "/var/lib/piphi", "mode": "rw"}
    ]


@pytest.mark.parametrize("mode,network,local_only", [
    ("managed", "host", True),
    ("managed", "bridge", False),
    ("manual", "host", False),
])
def test_runtime_http(tmp_path, mode, network, local_only):
    root = Path(__file__).resolve().parents[1]
    dockerfile = (root / "Dockerfile").read_text()
    command = json.loads(dockerfile.split("\nCMD ")[-1])
    healthcheck = dockerfile.split('CMD python -c "')[1].split('"')[0]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith("PIPHI_")}
    env.update(
        PYTHONPATH=os.pathsep.join([str(root / "src"), env.get("PYTHONPATH", "")]),
        PORT=str(port), PIPHI_RUNTIME_MODE=mode, PIPHI_RUNTIME_NETWORK_MODE=network,
        PIPHI_AUTOMATION_LEDGER_PATH=str(tmp_path / "ledger.sqlite3"),
        PIPHI_TUYA_STATE_PATH=str(tmp_path / "state.json"),
    )
    if mode == "managed":
        env["PIPHI_RUNTIME_PORT"] = "4191"
        env.update(PIPHI_CONTAINER_ID="instance-a", PIPHI_INTEGRATION_INTERNAL_TOKEN="test-token")
    assert command[:2] == ["python", "-m"]
    with subprocess.Popen(
        [sys.executable, *command[1:]], cwd=tmp_path, env=env
    ) as process:
        try:
            deadline = time.monotonic() + 15
            while True:
                client = HTTPConnection("127.0.0.1", port, timeout=2)
                try:
                    client.request("GET", "/health")
                    response = client.getresponse()
                    assert response.status == 200
                    assert json.load(response)["status"] == "ok"
                    break
                except (ConnectionRefusedError, TimeoutError):
                    assert process.poll() is None and time.monotonic() < deadline
                    time.sleep(0.1)
                finally:
                    client.close()
            if mode == "managed":
                with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as api:
                    token = {"X-PiPhi-Integration-Token": "test-token"}
                    headers = {**token, "X-Container-Id": "instance-a"}
                    payload = api.get("/entities", headers=headers).raise_for_status().json()
                    assert {
                        name for name, definition in payload["capabilities"].items()
                        if definition["kind"] == "action"
                    } == {"refresh"}
                    assert set(payload["commands"]) == {"refresh"}
                    assert "power" in payload["capabilities"]
                    snapshot = {"container_id": "instance-a", "generation": 1, "configs": []}
                    for invalid in (token, {**token, "X-Container-Id": "other"}, {"X-Container-Id": "instance-a"}):
                        assert api.post("/config", headers=invalid, json={}).status_code == 401
                        assert api.post("/config/sync", headers=invalid, json=snapshot).status_code == 401
                    assert api.post("/config/sync", headers=headers, json=snapshot).status_code == 200
            with socket.socket() as probe:
                probe.settimeout(2)
                assert (probe.connect_ex(("127.0.0.2", port)) != 0) == local_only
            subprocess.run(
                [sys.executable, "-c", healthcheck], cwd=tmp_path, env=env,
                check=True, timeout=8,
            )
        finally:
            process.terminate()
