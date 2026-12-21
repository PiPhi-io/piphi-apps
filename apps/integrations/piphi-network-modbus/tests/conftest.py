import pytest


@pytest.fixture(autouse=True)
def isolated_journal(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPHI_MODBUS_PULSE_JOURNAL_PATH", str(tmp_path / "pulse.sqlite"))


@pytest.fixture
def core_headers(monkeypatch):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "secured-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "secured-token")
    return {"X-Container-Id": "secured-container", "X-PiPhi-Integration-Token": "secured-token"}
