from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def provision_runtime(monkeypatch):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "runtime-123")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "secret-token")
    monkeypatch.setenv("RTL433_INGEST_TOKEN", "bridge-secret")


os.environ.setdefault(
    "PIPHI_AUTOMATION_LEDGER_PATH",
    f"/tmp/opencode/rtl433-actions-{os.getpid()}.sqlite3",
)
os.environ.setdefault(
    "RTL433_DISCOVERY_CACHE_PATH",
    f"/tmp/opencode/rtl433-discovery-{os.getpid()}.json",
)
SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
