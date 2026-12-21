import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


@pytest.fixture(autouse=True)
def core_headers(monkeypatch, tmp_path):
    from piphi_network_steam.runtime_auth import release_identity

    monkeypatch.setenv("PIPHI_CONTAINER_ID", "steam-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-runtime-token")
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(tmp_path / "snapshot.json"))
    yield {"X-Container-Id": "steam-container", "X-PiPhi-Integration-Token": "test-runtime-token"}
    # Direct handler and ASGITransport tests do not enter the application lifespan.
    release_identity()
