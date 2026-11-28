from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx
import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = PROJECT_ROOT / "src"
TEST_DATA = Path(f"/tmp/opencode/piphi-tesla-tests-{os.getpid()}")
os.environ.setdefault("PIPHI_TESLA_DATA_DIR", str(TEST_DATA))
os.environ.setdefault("PIPHI_AUTOMATION_LEDGER_PATH", str(TEST_DATA / "automation.sqlite3"))
os.environ.setdefault("PIPHI_INTEGRATION_INTERNAL_TOKEN", "tesla-runtime-test-token")
os.environ.setdefault("PIPHI_TESLA_CLIENT_ID", "fixture-client")
os.environ.setdefault("PIPHI_TESLA_CLIENT_SECRET", "fixture-secret")
os.environ.setdefault("PIPHI_TESLA_REDIRECT_URI", "http://fixture.invalid/oauth/callback")
os.environ.setdefault("PIPHI_TESLA_FAKE_FLEET", "release-qualification-v1")
if str(SRC_PATH) not in sys.path:
    sys.path.insert(0, str(SRC_PATH))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from piphi_network_tesla_ev.app import (  # noqa: E402
    _fake_transport,
    app,
    oauth_flows,
    registry,
    service,
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def reset_runtime() -> None:
    """Give every test the isolated config-entry state HA tests expect."""
    service.data = {"schema_version": 1, "configs": {}, "budgets": {}, "backoff": {}}
    service.credentials.path.unlink(missing_ok=True)
    service._persist()
    registry.entries.clear()
    registry.state_snapshots.clear()
    registry.recent_events.clear()
    oauth_flows.clear()
    assert _fake_transport is not None
    _fake_transport.requests.clear()
    _fake_transport.failures.clear()
    _fake_transport.vehicle_state = "asleep"
    _fake_transport.hide_private = False
    _fake_transport.refresh_generation = 0
    _fake_transport.valid_refresh_token = "fixture-refresh-0"
    _fake_transport.valid_access_token = ""
    _fake_transport.revoked = False


@pytest.fixture
async def client() -> httpx.AsyncClient:
    """Exercise the complete ASGI contract without opening a network socket."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as value:
        yield value
