from __future__ import annotations

import os
import sys
import tempfile
from functools import partial
from pathlib import Path

import httpx
import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = PROJECT_ROOT / "src"
TEST_DATA = Path(tempfile.mkdtemp(prefix="piphi-tesla-tests-"))
os.environ["PIPHI_TESLA_DATA_DIR"] = str(TEST_DATA)
os.environ["PIPHI_AUTOMATION_LEDGER_PATH"] = str(TEST_DATA / "automation.sqlite3")
os.environ["PIPHI_INTEGRATION_INTERNAL_TOKEN"] = "tesla-runtime-test-token"
os.environ["PIPHI_TESLA_CLIENT_ID"] = "fixture-client"
os.environ["PIPHI_TESLA_CLIENT_SECRET"] = "fixture-secret"
os.environ["PIPHI_TESLA_REDIRECT_URI"] = "https://fixture.invalid/oauth/callback"
if str(SRC_PATH) not in sys.path:
    sys.path.insert(0, str(SRC_PATH))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fake_fleet import FakeFleetTransport  # noqa: E402
from piphi_network_tesla_ev.app import (  # noqa: E402
    app,
    oauth_flows,
    registry,
    service,
)
from piphi_network_tesla_ev.oauth import TeslaOAuthClient  # noqa: E402
from piphi_network_tesla_ev.tesla import TeslaClient  # noqa: E402


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _fake_transport(monkeypatch: pytest.MonkeyPatch) -> FakeFleetTransport:
    transport = FakeFleetTransport()
    clock = transport.clock
    monkeypatch.setattr(service, "clock", clock)
    monkeypatch.setattr(oauth_flows, "clock", clock.monotonic)
    monkeypatch.setattr(service, "client_factory", partial(TeslaClient, transport=transport, now=clock.now))
    monkeypatch.setattr(service, "oauth_factory", partial(TeslaOAuthClient, transport=transport, wall_clock=clock.time))
    return transport


@pytest.fixture(autouse=True)
def reset_runtime() -> None:
    """Give every test the isolated config-entry state HA tests expect."""
    service.data = {"schema_version": 1, "configs": {}, "budgets": {}, "backoff": {}}
    service.locks.clear()
    service.credentials.path.unlink(missing_ok=True)
    service._persist()
    registry.entries.clear()
    registry.state_snapshots.clear()
    registry.recent_events.clear()
    oauth_flows.clear()


@pytest.fixture
async def client() -> httpx.AsyncClient:
    """Exercise the complete ASGI contract without opening a network socket."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as value:
        yield value
