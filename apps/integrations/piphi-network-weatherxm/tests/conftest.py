from __future__ import annotations

import os
from pathlib import Path
import sys

import httpx
import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = PROJECT_ROOT / "src"
os.environ.setdefault(
    "PIPHI_AUTOMATION_LEDGER_PATH",
    f"/tmp/piphi-weatherxm-automation-actions-{os.getpid()}.sqlite3",
)
if str(SRC_PATH) not in sys.path:
    sys.path.insert(0, str(SRC_PATH))

from piphi_network_weatherxm import state


@pytest.fixture(autouse=True)
def isolated_delivery(monkeypatch):
    def block_network(*args, **kwargs):
        pytest.fail("Unexpected network access: use an in-process peer")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", block_network)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", block_network)
    deliveries = []
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: deliveries.append(kw))
    return deliveries


@pytest.fixture
def core_headers(monkeypatch):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "worker-a")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-only-token")
    return {"X-Container-Id": "worker-a", "X-PiPhi-Integration-Token": "test-only-token"}
