from __future__ import annotations

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from piphi_network_octopus_energy import persistence
from piphi_network_octopus_energy.persistence import RuntimeStore


def test_missing_cache_does_not_create_directory(tmp_path):
    path = tmp_path / "private" / "runtime.json"
    assert RuntimeStore(path).load() == {"schema_version": 1, "entries": {}}
    assert not path.parent.exists()


def test_private_cache_atomic_replacement_and_restart(tmp_path, monkeypatch):
    path = tmp_path / "private" / "runtime.json"
    RuntimeStore(path).save({"tariff": {"alias": "東京", "current_rate": -2.5}})
    original = path.read_bytes()

    def failed_replace(*args):
        raise OSError("fixture replace failure")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", failed_replace)
        with pytest.raises(OSError, match="fixture replace"):
            RuntimeStore(path).save({"tariff": {"current_rate": 99}})
    assert path.read_bytes() == original
    assert list(path.parent.iterdir()) == [path]
    RuntimeStore(path).save({"tariff": {"current_rate": 12.5}})
    assert RuntimeStore(path).load()["entries"] == {"tariff": {"current_rate": 12.5}}
    restored = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            "-c",
            (
                "import json, sys; from piphi_network_octopus_energy.persistence import RuntimeStore; "
                "print(json.dumps(RuntimeStore(sys.argv[1]).load()))"
            ),
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert json.loads(restored.stdout)["entries"] == {"tariff": {"current_rate": 12.5}}


@pytest.mark.parametrize("failure", ["fchmod", "fdopen"])
def test_posix_permission_or_stream_failure_closes_descriptor(
    tmp_path, monkeypatch, failure
):
    descriptors = []
    mkstemp = persistence.tempfile.mkstemp

    def tracked_mkstemp(**kwargs):
        descriptor, temporary = mkstemp(**kwargs)
        descriptors.append(descriptor)
        return descriptor, temporary

    def fail(*args, **kwargs):
        raise OSError("fixture permission or stream failure")

    # Exercise the POSIX path on either OS without changing process-wide os.name.
    proxy = SimpleNamespace(
        name="posix",
        fchmod=fail if failure == "fchmod" else lambda *args: None,
        fdopen=fail if failure == "fdopen" else os.fdopen,
        close=os.close,
        path=os.path,
        unlink=os.unlink,
        replace=os.replace,
        fsync=os.fsync,
    )
    monkeypatch.setattr(persistence, "os", proxy)
    monkeypatch.setattr(persistence.tempfile, "mkstemp", tracked_mkstemp)
    with pytest.raises(OSError, match="fixture permission or stream"):
        RuntimeStore(tmp_path / "runtime.json").save({})
    with pytest.raises(OSError):
        os.fstat(descriptors[0])
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows owner and DACL behavior")
@pytest.mark.parametrize("directory", [False, True])
def test_unknown_existing_acl_is_rejected_without_adoption(tmp_path, directory):
    path = tmp_path / "private" / "runtime.json"
    store = RuntimeStore(path)
    store.save({"original": True})
    target = path.parent if directory else path
    subprocess.run(
        ["icacls", str(target), "/grant", "*S-1-1-0:(R)"],
        check=True,
        capture_output=True,
    )
    before = path.read_bytes()
    for operation in (store.load, lambda: store.save({"replacement": True})):
        with pytest.raises(PermissionError, match="owner-private"):
            operation()
    assert path.read_bytes() == before


@pytest.mark.skipif(os.name != "nt", reason="Windows owner and DACL behavior")
def test_inherited_existing_directory_requires_explicit_migration(tmp_path):
    directory = tmp_path / "existing"
    directory.mkdir()
    for operation in (
        lambda: RuntimeStore(directory / "runtime.json").load(),
        lambda: RuntimeStore(directory / "runtime.json").save({}),
    ):
        with pytest.raises(PermissionError, match="owner-private"):
            operation()
    assert list(directory.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows owner and DACL behavior")
def test_acl_is_private_before_any_cache_content_is_written(tmp_path, monkeypatch):
    from piphi_network_octopus_energy import windows_private as private

    stream = private._stream
    checked = []

    def check_before_write(handle, *, write=False):
        if write:
            with private._identity() as (sid, sid_text):
                private._verify(handle, sid, sid_text, False)
            checked.append(True)
        return stream(handle, write=write)

    monkeypatch.setattr(private, "_stream", check_before_write)
    path = tmp_path / "private" / "runtime.json"
    RuntimeStore(path).save({"original": True})
    RuntimeStore(path).save({"replacement": True})
    assert checked == [True, True]
    assert RuntimeStore(path).load()["entries"] == {"replacement": True}


@pytest.mark.skipif(
    os.name != "nt", reason="Windows hard-link and alternate-stream behavior"
)
def test_aliased_cache_is_not_read_or_replaced(tmp_path):
    path = tmp_path / "private" / "runtime.json"
    store = RuntimeStore(path)
    store.save({"original": True})
    alias = tmp_path / "alias.json"
    os.link(path, alias)
    for operation in (store.load, lambda: store.save({})):
        with pytest.raises(PermissionError, match="aliased"):
            operation()
    assert json.loads(alias.read_text())["entries"] == {"original": True}
    for operation in (
        RuntimeStore(str(path) + ":hidden").load,
        lambda: RuntimeStore(str(path) + ":hidden").save({}),
    ):
        with pytest.raises(PermissionError, match="alternate streams"):
            operation()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction behavior")
def test_junction_directory_is_rejected(tmp_path):
    path = tmp_path / "private" / "runtime.json"
    store = RuntimeStore(path)
    store.save({"original": True})
    junction = tmp_path / "junction"
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(path.parent)],
        check=True,
        capture_output=True,
    )
    try:
        linked = RuntimeStore(junction / "runtime.json")
        for operation in (linked.load, lambda: linked.save({})):
            with pytest.raises(PermissionError, match="reparse"):
                operation()
    finally:
        junction.rmdir()
    assert store.load()["entries"] == {"original": True}


@pytest.mark.skipif(os.name != "nt", reason="Windows CRT handle ownership")
def test_windows_stream_open_failure_closes_duplicate(tmp_path, monkeypatch):
    from piphi_network_octopus_energy import windows_private as private

    path = tmp_path / "private" / "runtime.json"
    store = RuntimeStore(path)
    store.save({"original": True})
    descriptors = []
    open_handle = private.msvcrt.open_osfhandle

    def tracked_open(*args):
        descriptor = open_handle(*args)
        descriptors.append(descriptor)
        return descriptor

    def fail(*args, **kwargs):
        raise OSError("fixture stream failure")

    monkeypatch.setattr(private.msvcrt, "open_osfhandle", tracked_open)
    with monkeypatch.context() as patch:
        patch.setattr(os, "fdopen", fail)
        with pytest.raises(OSError, match="fixture stream failure"):
            store.save({"replacement": True})
    with pytest.raises(OSError):
        os.fstat(descriptors[0])
    assert list(path.parent.iterdir()) == [path]
    assert store.load()["entries"] == {"original": True}
