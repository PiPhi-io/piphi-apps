from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault(
    "PIPHI_AUTOMATION_LEDGER_PATH",
    f"/tmp/piphi-thinq-automation-actions-{os.getpid()}.sqlite3",
)
SRC_PATH = PROJECT_ROOT / "src"
TESTKIT_SRC_PATH = PROJECT_ROOT.parent / "piphi-runtime-testkit-python" / "src"
RUNTIME_KIT_SRC_PATH = PROJECT_ROOT.parent / "piphi-runtime-kit-python" / "src"

for path in (SRC_PATH, TESTKIT_SRC_PATH, RUNTIME_KIT_SRC_PATH):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from piphi_runtime_testkit_python import MockCoreServer  # noqa: E402


@pytest.fixture(autouse=True)
def managed_runtime(monkeypatch):
    from piphi_network_thinqconnect.lib import lifespan

    monkeypatch.setenv("PIPHI_CONTAINER_ID", "runtime-456")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "secret-token")

    async def no_core_sync(*args, **kwargs):
        pass

    # Exercise the kit's managed env bootstrap without contacting Core.
    monkeypatch.setattr(lifespan, "startup_sync", no_core_sync)


@pytest.fixture
def provider_peer(monkeypatch):
    from provider_peer import SimulatedThinQClient
    from piphi_network_thinqconnect.contract.config import routes
    from piphi_network_thinqconnect.contract.discovery import discovery

    peer = SimulatedThinQClient()
    monkeypatch.setattr(routes, "thinq_client", peer)
    monkeypatch.setattr(discovery, "thinq_client", peer)
    monkeypatch.setattr(routes, "schedule_telemetry_delivery", lambda **kwargs: None)
    monkeypatch.setattr(routes, "schedule_event_send", lambda **kwargs: None)
    return peer


@pytest.fixture
def mock_core():
    server = MockCoreServer()
    try:
        yield server
    finally:
        server.shutdown()
