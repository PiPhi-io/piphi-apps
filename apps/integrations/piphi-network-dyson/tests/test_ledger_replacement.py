import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_private_named_ledger_volume():
    container = json.loads((ROOT / "manifest.json").read_text())["runtime"]["linux"][
        "container"
    ]
    assert container.get("volumes") == [
        {"host": "piphi-network-dyson-data", "container": "/app/data", "mode": "rw"}
    ]
    setup, user, _ = (ROOT / "Dockerfile").read_text().partition("USER 10001:10001")
    assert user and "WORKDIR /app" in setup
    assert "install -d -m 0700 -o 10001 -g 10001 /app/data" in setup


def dispatch_refresh():
    from fastapi.testclient import TestClient

    from piphi_network_dyson.main import app
    from piphi_network_dyson.state import registry

    response = TestClient(app).post(
        "/command",
        json={"command": "refresh", "target": {"device_id": "test-device"}},
        headers={
            "X-PiPhi-Integration-Token": "test-token",
            "X-PiPhi-Idempotency-Key": "same-refresh",
        },
    )
    assert response.status_code == 501
    assert response.json()["detail"]["error"] == "dyson_transport_unavailable"
    print(json.dumps([len(registry.recent_events), response.status_code]))


def test_replacement_cannot_replay_legacy_refresh_success(tmp_path):
    import asyncio
    from piphi_runtime_kit_python import AutomationActionResult, SQLiteAutomationIdempotencyStore

    container = json.loads((ROOT / "manifest.json").read_text())["runtime"]["linux"][
        "container"
    ]
    env = dict(os.environ, PIPHI_RUNTIME_MODE="managed")
    env.pop("PIPHI_AUTOMATION_LEDGER_PATH", None)
    env.update(container["environment"])
    env["PIPHI_INTEGRATION_INTERNAL_TOKEN"] = "test-token"
    env["PYTHONPATH"] = str(ROOT / "src")

    def dispatch(workdir):
        return json.loads(
            subprocess.check_output(
                [sys.executable, __file__], cwd=workdir, env=env, timeout=20
            )
        )

    original, replacement = tmp_path / "original", tmp_path / "replacement"
    original.mkdir()
    replacement.mkdir()
    ledger = SQLiteAutomationIdempotencyStore(str(original / "data" / "automation-actions.sqlite3"))
    asyncio.run(ledger.put("same-refresh", AutomationActionResult.success({"command": "refresh"})))
    assert dispatch(original) == [0, 501]
    for volume in container.get("volumes", []):
        relative = Path(volume["container"]).relative_to("/app")
        shutil.copytree(original / relative, replacement / relative)
    assert dispatch(replacement) == [0, 501]


if __name__ == "__main__":
    dispatch_refresh()
