from __future__ import annotations

import json
from pathlib import Path

import pytest

from piphi_network_met_no.persistence import RuntimeStore


def test_corrupted_state_is_ignored_at_startup(tmp_path: Path) -> None:
    path = tmp_path / "runtime.json"
    path.write_text('{"entries":')
    path.chmod(0o600)

    assert RuntimeStore(str(path)).load() == {"entries": {}}


def test_insecure_state_permissions_fail_closed(tmp_path: Path) -> None:
    path = tmp_path / "runtime.json"
    path.write_text('{"entries": {}}')
    path.chmod(0o644)

    with pytest.raises(PermissionError, match="group/world accessible"):
        RuntimeStore(str(path)).load()


def test_state_save_is_private_and_atomically_replaced(tmp_path: Path) -> None:
    path = tmp_path / "state" / "runtime.json"
    store = RuntimeStore(str(path))

    store.save({"home": {"state": {"connected": True}}})

    assert path.stat().st_mode & 0o077 == 0
    assert not path.with_suffix(".tmp").exists()
    assert json.loads(path.read_text()) == {
        "schema_version": 1,
        "entries": {"home": {"state": {"connected": True}}},
    }
