from __future__ import annotations

import os
import sys
from pathlib import Path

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


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
