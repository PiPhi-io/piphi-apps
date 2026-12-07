from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from piphi_network_met_no.persistence import RuntimeStore


def test_missing_cache_is_empty_without_creating_state(tmp_path: Path) -> None:
    path = tmp_path / "private" / "runtime.json"
    assert RuntimeStore(str(path)).load() == {"entries": {}}
    assert not path.parent.exists()


def test_corrupted_state_is_ignored_at_startup(tmp_path: Path) -> None:
    path = tmp_path / "state" / "runtime.json"
    RuntimeStore(str(path)).save({})
    path.write_text('{"entries":')
    path.chmod(0o600)

    assert RuntimeStore(str(path)).load() == {"entries": {}}


@pytest.mark.skipif(os.name == "nt", reason="Windows permissions are DACLs, not mode bits")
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

    if os.name != "nt":
        assert path.stat().st_mode & 0o077 == 0
    assert store.load()["entries"] == {"home": {"state": {"connected": True}}}
    assert not path.with_suffix(".tmp").exists()
    assert json.loads(path.read_text()) == {
        "schema_version": 1,
        "entries": {"home": {"state": {"connected": True}}},
    }


@pytest.mark.skipif(os.name != "nt", reason="Windows DACL behavior")
def test_windows_private_cache_survives_replacement_and_restart(tmp_path: Path) -> None:
    path = tmp_path / "private" / "runtime.json"
    RuntimeStore(str(path)).save({"location": {"latitude": 59.9}})
    RuntimeStore(str(path)).save({"location": {"latitude": 60.0}})
    assert RuntimeStore(str(path)).load()["entries"] == {"location": {"latitude": 60.0}}


@pytest.mark.skipif(os.name != "nt", reason="Windows DACL behavior")
@pytest.mark.parametrize("unsafe_directory", [False, True])
def test_windows_unsafe_acl_is_not_adopted(tmp_path: Path, unsafe_directory: bool) -> None:
    import subprocess

    path = tmp_path / "private" / "runtime.json"
    store = RuntimeStore(str(path))
    store.save({"original": True})
    target = path.parent if unsafe_directory else path
    subprocess.run(
        ["icacls", str(target), "/grant", "*S-1-1-0:(R)"],
        check=True, capture_output=True,
    )
    original = path.read_bytes()
    for operation in (store.load, lambda: store.save({"replacement": True})):
        with pytest.raises(PermissionError, match="owner-private"):
            operation()
    assert path.read_bytes() == original


@pytest.mark.skipif(os.name != "nt", reason="Windows alias behavior")
def test_windows_hardlinked_state_is_not_read_or_replaced(tmp_path: Path) -> None:
    path = tmp_path / "private" / "runtime.json"
    store = RuntimeStore(str(path))
    store.save({"original": True})
    alias = tmp_path / "alias.json"
    os.link(path, alias)
    for operation in (store.load, lambda: store.save({"replacement": True})):
        with pytest.raises(PermissionError, match="aliased"):
            operation()
    assert json.loads(alias.read_text())["entries"] == {"original": True}


@pytest.mark.skipif(os.name != "nt", reason="Windows reparse behavior")
def test_windows_junction_cache_directory_is_rejected(tmp_path: Path) -> None:
    import subprocess

    path = tmp_path / "private" / "runtime.json"
    store = RuntimeStore(str(path))
    store.save({"original": True})
    junction = tmp_path / "junction"
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(path.parent)],
        check=True, capture_output=True,
    )
    try:
        linked = RuntimeStore(str(junction / path.name))
        for operation in (linked.load, lambda: linked.save({"replacement": True})):
            with pytest.raises(PermissionError, match="reparse"):
                operation()
    finally:
        junction.rmdir()
    assert store.load()["entries"] == {"original": True}


@pytest.mark.skipif(os.name != "nt", reason="Windows DACL behavior")
def test_windows_existing_inherited_directory_is_not_repaired(tmp_path: Path) -> None:
    directory = tmp_path / "existing"
    directory.mkdir()
    with pytest.raises(PermissionError, match="owner-private"):
        RuntimeStore(str(directory / "runtime.json")).save({})
    assert list(directory.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows alternate stream behavior")
def test_windows_alternate_stream_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "private" / "runtime.json"
    store = RuntimeStore(str(path))
    store.save({"original": True})
    stream = RuntimeStore(str(path) + ":hidden")
    for operation in (stream.load, lambda: stream.save({})):
        with pytest.raises(PermissionError, match="alternate streams"):
            operation()
    assert store.load()["entries"] == {"original": True}


@pytest.mark.skipif(os.name != "nt", reason="Windows atomic cache behavior")
def test_windows_failed_replace_preserves_state_and_cleans_own_temporary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "private" / "runtime.json"
    store = RuntimeStore(str(path))
    store.save({"original": True})

    def fail_replace(*_args):
        raise OSError("replace unavailable")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="replace unavailable"):
        store.save({"replacement": True})
    assert store.load()["entries"] == {"original": True}
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.skipif(os.name != "nt", reason="Windows symlink behavior")
def test_windows_file_symlink_is_rejected_without_touching_target(tmp_path: Path) -> None:
    target = tmp_path / "private" / "runtime.json"
    store = RuntimeStore(str(target))
    store.save({"original": True})
    alias = target.with_name("alias.json")
    try:
        alias.symlink_to(target)
    except OSError as exc:
        if exc.winerror == 1314:
            pytest.skip("host does not permit creating symlinks without elevation")
        raise
    linked = RuntimeStore(str(alias))
    for operation in (linked.load, lambda: linked.save({})):
        with pytest.raises(PermissionError, match="reparse"):
            operation()
    assert store.load()["entries"] == {"original": True}
