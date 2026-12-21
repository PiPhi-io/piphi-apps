"""After installing the wheel: python -I -m pytest --noconftest tests/check_wheel.py"""

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import piphi_network_tuya


@pytest.mark.parametrize("name", ["manifest", "behaviors"])
def test_wheel_static_metadata(name, tmp_path, monkeypatch):
    installed = Path(piphi_network_tuya.__file__).resolve()
    assert installed.is_relative_to(Path(sys.prefix).resolve())
    source = Path(__file__).resolve().parents[1] / "src"
    assert not installed.is_relative_to(source)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "wheel-test")
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "wheel")
    monkeypatch.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(tmp_path / "ledger.sqlite3"))
    monkeypatch.setenv("PIPHI_TUYA_STATE_PATH", str(tmp_path / "state.json"))
    from piphi_network_tuya.main import app

    headers = {"X-PiPhi-Integration-Token": "wheel-test", "X-Container-Id": "wheel"}
    with TestClient(app, headers=headers) as client:
        response = client.get(f"/{name}.static.json").raise_for_status()
    assert response.json() == json.loads((source / f"{name}.json").read_bytes())
