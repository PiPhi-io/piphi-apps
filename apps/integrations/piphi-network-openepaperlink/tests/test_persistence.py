import errno
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from piphi_network_openepaperlink import persistence


def test_create_and_replace_snapshot(tmp_path):
    path = tmp_path / "tags-Δ.json"
    persistence.save_state({"first": {}}, path)
    assert set(persistence.load_state(path)) == {"first"}
    persistence.save_state({"second": {}}, path)
    assert set(persistence.load_state(path)) == {"second"}
    assert list(tmp_path.iterdir()) == [path]


def test_interrupted_writer_never_publishes_partial_json(tmp_path):
    path = tmp_path / "state.json"
    persistence.save_state({"previous": {}}, path)
    original = path.read_bytes()
    writer = """
import os, sys
from pathlib import Path
from piphi_network_openepaperlink import persistence

def interrupt(payload, stream, **kwargs):
    stream.write('{"entries":')
    stream.flush()
    os.fsync(stream.fileno())
    os._exit(73)

persistence.json.dump = interrupt
persistence.save_state({"new": {}}, Path(sys.argv[1]))
"""
    child = subprocess.run(
        [sys.executable, "-c", writer, str(path)],
        env={**os.environ, "PYTHONPATH": str(Path(persistence.__file__).parents[1])},
        check=False,
        timeout=10,
    )
    assert child.returncode == 73
    assert path.read_bytes() == original
    assert set(persistence.load_state(path)) == {"previous"}
    persistence.save_state({"recovered": {}}, path)
    assert set(persistence.load_state(path)) == {"recovered"}


def test_file_sync_error_preserves_previous_snapshot_and_cleans_temp(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_bytes(b"previous")

    def fail_sync(fd):
        raise OSError(errno.EIO, "file sync failed")

    monkeypatch.setattr(os, "fsync", fail_sync)
    with pytest.raises(OSError, match="file sync failed"):
        persistence.save_state({}, path)
    assert path.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing semantics")
def test_windows_sharing_violation_propagates_and_keeps_old_file(tmp_path):
    path = tmp_path / "state.json"
    path.write_bytes(b"previous")
    with path.open("rb") as held:
        with pytest.raises(PermissionError) as exc:
            persistence.save_state({}, path)
        assert exc.value.winerror in (5, 32)
        assert held.read() == b"previous"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("failure", ["open", "fsync"])
def test_posix_directory_errors_after_replace_propagate(tmp_path, monkeypatch, failure):
    path = tmp_path / "state.json"
    real_open, real_sync, real_close = os.open, os.fsync, os.close
    directory_fd = 987654
    closed = []

    def open_directory(name, flags, *args, **kwargs):
        if name != path.parent:
            return real_open(name, flags, *args, **kwargs)
        if failure == "open":
            raise PermissionError(errno.EACCES, "directory open failed")
        return directory_fd

    def sync(fd):
        if fd == directory_fd:
            raise OSError(errno.EIO, "directory fsync failed")
        real_sync(fd)

    def close(fd):
        if fd == directory_fd:
            closed.append(fd)
        else:
            real_close(fd)

    monkeypatch.setattr(persistence, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(os, "open", open_directory)
    monkeypatch.setattr(os, "fsync", sync)
    monkeypatch.setattr(os, "close", close)
    with pytest.raises(persistence.SnapshotDurabilityUncertain) as error:
        persistence.save_state({"new": {}}, path)
    assert f"directory {failure} failed" in str(error.value.__cause__)
    assert closed == ([directory_fd] if failure == "fsync" else [])
    assert set(persistence.load_state(path)) == {"new"}
    assert list(tmp_path.iterdir()) == [path]
