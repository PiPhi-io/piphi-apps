import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
LEDGER = "PIPHI_AUTOMATION_LEDGER_PATH"
DATA_SETUP = "install -d -m 0700 -o 10001 -g 10001 /app/data"


def container():
    return json.loads((ROOT / "manifest.json").read_text())["runtime"]["linux"]["container"]


def test_fresh_volume_uses_copy_up():
    assert container()["volumes"] == [
        {"host": "piphi-network-huawei-solar-data", "container": "/app/data", "mode": "rw"}
    ]


def test_data_directory_matches_runtime_identity():
    image = (ROOT / "Dockerfile").read_text().rsplit("FROM ", 1)[1]
    assert [line for line in image.splitlines() if line.startswith("USER ")] == [
        "USER 10001:10001"
    ]
    assert image.split("USER ")[0].rstrip().endswith(DATA_SETUP)


@pytest.mark.skipif(
    sys.platform != "linux" or os.geteuid() != 0, reason="needs Linux UID switching"
)
def test_linux_worker_can_create_sqlite_ledger():
    probe = (
        "import sqlite3; sqlite3.connect('automation-actions.sqlite3')"
        ".execute('CREATE TABLE actions(id INTEGER)')"
    )
    # pytest's private temp ancestors are not traversable by the worker UID.
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        data = Path(directory)
        subprocess.run([*DATA_SETUP.split()[:-1], directory], check=True)
        assert data.stat().st_mode & 0o777 == 0o700
        subprocess.run(
            [sys.executable, "-c", probe],
            cwd=data,
            user=10001,
            group=10001,
            extra_groups=[],
            check=True,
        )
        assert (data / "automation-actions.sqlite3").stat().st_uid == 10001


def test_replacement_replays_predecessor_ledger(monkeypatch, tmp_path):
    # Core matches inspected binds and named volumes by destination, not source.
    predecessor = tmp_path / "operator-selected"
    predecessor.mkdir()
    previous = predecessor / "automation-actions.sqlite3"
    (mount,) = container()["volumes"]
    assert mount["container"] == "/app/data"
    ledger = PurePosixPath(container()["environment"][LEDGER])
    replacement = predecessor / ledger.relative_to(mount["container"])
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "solar-test")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "solar-test-token")
    for path, phase in [(previous, "first"), (replacement, "replacement")]:
        monkeypatch.setenv(LEDGER, str(path))
        subprocess.run([sys.executable, __file__, phase], cwd=tmp_path, check=True, timeout=30)
        assert previous.is_file()


if __name__ == "__main__":
    from fastapi.testclient import TestClient

    from piphi_network_huawei_solar import state
    from piphi_network_huawei_solar.app import create_app
    from piphi_network_huawei_solar.schemas import DeviceConfig

    replay = sys.argv[1] == "replacement"
    entry = state.make_entry(DeviceConfig(id="solar", host="127.0.0.1", container_id="solar-test"))
    state.registry.set("solar", entry)
    state.schedule_telemetry_delivery = lambda **kwargs: None
    state.read_sun2000 = AsyncMock(
        return_value=SimpleNamespace(active_power_w=777, daily_yield_kwh=3.5)
    )
    response = TestClient(create_app()).post(
        "/command",
        json={"command": "refresh", "config_id": "solar", "device_id": entry["device_id"]},
        headers={"X-PiPhi-Idempotency-Key": "solar-refresh-1", "X-Container-Id": "solar-test",
                 "X-PiPhi-Integration-Token": "solar-test-token"},
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "success" and result["active_power_w"] == 777, result
    assert result["replayed"] is replay
    assert state.read_sun2000.await_count == (0 if replay else 1)
