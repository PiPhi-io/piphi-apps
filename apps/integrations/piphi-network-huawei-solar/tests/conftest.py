import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
os.environ.setdefault(
    "PIPHI_AUTOMATION_LEDGER_PATH",
    f"/tmp/opencode/huawei-solar-actions-{os.getpid()}.sqlite3",
)
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


@pytest.fixture
def runtime_headers(monkeypatch):
    from piphi_network_huawei_solar.runtime_auth import scope

    scope.reset()
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "solar-token")
    monkeypatch.setattr("piphi_network_huawei_solar.state.schedule_telemetry_delivery", lambda **kw: None)
    yield {"X-Container-Id": "container", "X-PiPhi-Integration-Token": "solar-token"}
    scope.reset()


@pytest.fixture
def offline_inverter(monkeypatch):
    reader = AsyncMock(return_value=SimpleNamespace(active_power_w=150, daily_yield_kwh=1.5))
    monkeypatch.setattr("piphi_network_huawei_solar.state.read_sun2000", reader)
    return reader
