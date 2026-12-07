from __future__ import annotations

import os

import pytest

os.environ.setdefault("PIPHI_ALLOW_UNAUTHENTICATED", "true")


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from piphi_network_octopus_energy import state

    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    monkeypatch.setenv(
        "PIPHI_OCTOPUS_STATE_PATH", str(tmp_path / "private" / "runtime.json")
    )
    monkeypatch.setenv(
        "PIPHI_AUTOMATION_LEDGER_PATH", str(tmp_path / "actions.sqlite3")
    )
    for config_id in list(state.registry.ids()):
        state.registry.remove(config_id)
    yield
    for config_id in list(state.registry.ids()):
        state.registry.remove(config_id)
