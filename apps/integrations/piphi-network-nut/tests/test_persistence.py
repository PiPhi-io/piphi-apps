from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest

from piphi_network_nut.persistence import StateStore
from private_assertions import assert_private_state

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="real Win32 ACL/alias behavior")


def test_missing_state_is_empty_without_creating_directory(tmp_path: Path) -> None:
    path = tmp_path / "private" / "state.json"
    assert StateStore(str(path)).load() == {}
    assert not path.parent.exists()


def test_private_state_replacement_restart_and_delete(tmp_path: Path) -> None:
    path = tmp_path / "private" / "state.json"
    original = {"server": {"baseline": {"ups": {"on_battery": True, "low_battery": False}}}}
    StateStore(str(path)).save(original)
    assert_private_state(path)
    assert StateStore(str(path)).load() == original
    StateStore(str(path)).save({**original, "other": {"last_good": {}}})
    assert_private_state(path)
    restarted = StateStore(str(path))
    restarted.delete("other")
    assert restarted.load() == original
    assert_private_state(path)
    assert list(path.parent.iterdir()) == [path]


@WINDOWS
def test_windows_owner_private_acl_is_present_before_first_byte(tmp_path: Path, monkeypatch) -> None:
    from piphi_network_nut import windows_private

    path = tmp_path / "private" / "state.json"
    original_stream = windows_private._stream
    observed = []

    def checked_stream(handle, *, write=False):
        if write:
            temporary, = path.parent.glob(".*.tmp")
            assert temporary.stat().st_size == 0
            assert_private_state(temporary)
            observed.append(temporary)
        return original_stream(handle, write=write)

    monkeypatch.setattr(windows_private, "_stream", checked_stream)
    StateStore(str(path)).save({"must_be_private": True})
    assert len(observed) == 1
    assert StateStore(str(path)).load() == {"must_be_private": True}
    assert not observed[0].exists()


@WINDOWS
def test_windows_default_path_is_private_and_restarts(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPHI_NUT_STATE_PATH", raising=False)
    StateStore().save({"original": True})
    assert_private_state(tmp_path / "data" / "nut-state.json")
    assert StateStore().load() == {"original": True}


@WINDOWS
@pytest.mark.parametrize("directory", [False, True])
def test_windows_unsafe_acl_is_rejected_without_repair(tmp_path: Path, directory: bool) -> None:
    path = tmp_path / "private" / "state.json"
    store = StateStore(str(path))
    store.save({"original": True})
    target = path.parent if directory else path
    subprocess.run(["icacls", str(target), "/grant", "*S-1-1-0:(R)"], check=True, capture_output=True)
    before = path.read_bytes()
    acl = subprocess.run(["icacls", str(target)], check=True, capture_output=True).stdout
    for operation in (store.load, lambda: store.save({"replacement": True}), lambda: store.delete("original")):
        with pytest.raises(PermissionError, match="owner-private"):
            operation()
    assert path.read_bytes() == before
    assert subprocess.run(["icacls", str(target)], check=True, capture_output=True).stdout == acl


@WINDOWS
def test_windows_inherited_directory_is_not_adopted(tmp_path: Path) -> None:
    path = tmp_path / "existing" / "state.json"
    path.parent.mkdir()
    for operation in (StateStore(str(path)).load, lambda: StateStore(str(path)).save({})):
        with pytest.raises(PermissionError, match="owner-private"):
            operation()
    assert list(path.parent.iterdir()) == []


@WINDOWS
def test_windows_inherited_file_is_not_adopted(tmp_path: Path) -> None:
    path = tmp_path / "private" / "state.json"
    store = StateStore(str(path))
    store.save({})
    path.unlink()
    path.write_text('{"legacy":true}', encoding="utf-8")
    for operation in (store.load, lambda: store.save({})):
        with pytest.raises(PermissionError, match="owner-private"):
            operation()
    assert path.read_text() == '{"legacy":true}'


@WINDOWS
def test_windows_hardlinked_state_is_not_read_or_replaced(tmp_path: Path) -> None:
    path = tmp_path / "private" / "state.json"
    store = StateStore(str(path))
    store.save({"original": True})
    alias = tmp_path / "alias.json"
    os.link(path, alias)
    for operation in (store.load, lambda: store.save({"replacement": True})):
        with pytest.raises(PermissionError, match="aliased"):
            operation()
    assert json.loads(alias.read_text()) == {"original": True}


@WINDOWS
def test_windows_junction_ancestor_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "base" / "private" / "state.json"
    path.parent.parent.mkdir()
    store = StateStore(str(path))
    store.save({"original": True})
    junction = tmp_path / "junction"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(path.parent.parent)], check=True, capture_output=True)
    try:
        linked = StateStore(str(junction / "private" / path.name))
        for operation in (linked.load, lambda: linked.save({})):
            with pytest.raises(PermissionError, match="reparse"):
                operation()
    finally:
        junction.rmdir()
    assert store.load() == {"original": True}


@WINDOWS
@pytest.mark.parametrize("suffix", [":hidden", ".", " "])
def test_windows_alternate_stream_and_normalized_aliases_are_rejected(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / "private" / "state.json"
    store = StateStore(str(path))
    store.save({"original": True})
    alias = StateStore(str(path) + suffix)
    for operation in (alias.load, lambda: alias.save({})):
        with pytest.raises(PermissionError):
            operation()
    assert store.load() == {"original": True}
    assert list(path.parent.iterdir()) == [path]


@WINDOWS
@pytest.mark.parametrize("name", ["CON", "NUL.json"])
def test_windows_reserved_device_aliases_are_rejected(tmp_path: Path, name: str) -> None:
    store = StateStore(str(tmp_path / "private" / name))
    for operation in (store.load, lambda: store.save({})):
        with pytest.raises(PermissionError, match="aliases"):
            operation()
    assert not (tmp_path / "private").exists()


def test_failed_replace_preserves_state_and_removes_only_own_temporary(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "private" / "state.json"
    store = StateStore(str(path))
    store.save({"original": True})
    unrelated = path.parent / "unrelated.tmp"
    unrelated.write_text("not ours")

    def fail_replace(*_args):
        raise OSError("fixture replace failure")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="fixture replace failure"):
        store.save({"replacement": True})
    assert store.load() == {"original": True}
    assert set(path.parent.iterdir()) == {path, unrelated}
    assert unrelated.read_text() == "not ours"
    assert_private_state(path)
