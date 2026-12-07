from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from piphi_network_openepaperlink import persistence


def test_windows_default_state_uses_user_local_app_data(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("PIPHI_STATE_SNAPSHOT_PATH", raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert persistence.state_path() == tmp_path / "PiPhi" / "openepaperlink-state.json"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows directory I/O behavior")
def test_save_round_trips_without_opening_a_directory_on_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    original_open = os.open
    directory_opens = []

    def windows_open(path, flags, *args, **kwargs):
        if Path(path).is_dir():
            directory_opens.append(path)
            raise PermissionError("Windows cannot open a directory for fsync")
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(persistence.os, "open", windows_open)
    monkeypatch.setattr(sys, "platform", "win32")
    destination = tmp_path / "private" / "state.json"
    persistence.save_state({}, destination)
    assert persistence.load_state(destination) == {}
    assert directory_opens == []
    assert list(destination.parent.iterdir()) == [destination]
