import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = PROJECT_ROOT / "src"
os.environ.setdefault(
    "PIPHI_WASHDATA_STATE_PATH", f"/tmp/opencode/washdata-state-tests-{os.getpid()}.sqlite3"
)
os.environ.setdefault(
    "PIPHI_AUTOMATION_LEDGER_PATH", f"/tmp/opencode/washdata-actions-tests-{os.getpid()}.sqlite3"
)
if str(SRC_PATH) not in sys.path:
    sys.path.insert(0, str(SRC_PATH))


@pytest.fixture
def provisioned(monkeypatch, tmp_path):
    from piphi_network_washdata import state

    monkeypatch.setenv("PIPHI_CONTAINER_ID", "container-1")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "offline-fixture")
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", "installed-uuid")
    monkeypatch.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(tmp_path / "actions.db"))
    monkeypatch.setenv("PIPHI_WASHDATA_STATE_PATH", str(tmp_path / "state.db"))
    monkeypatch.setattr(state.runtime.auth, "container_id", "")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "")
    monkeypatch.setattr(state, "runtime_data", state.RuntimeData())
    monkeypatch.setattr(state.registry, "entries", {})
    monkeypatch.setattr(state.registry, "state_snapshots", {})
    monkeypatch.setattr(state.registry, "recent_events", [])
    monkeypatch.setattr(state.runtime.process_state, "current_generation", None)
    yield {"X-Container-Id": "container-1", "X-PiPhi-Integration-Token": "offline-fixture"}
