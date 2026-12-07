from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from piphi_network_openepaperlink import persistence, state

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows kernel ACL behavior")


def acl(path: Path) -> dict:
    script = (
        "$a=Get-Acl -LiteralPath $args[0];"
        "$r=@($a.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier]));"
        "@{owner=$a.GetOwner([System.Security.Principal.SecurityIdentifier]).Value;"
        "current=[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value;"
        "protected=$a.AreAccessRulesProtected;"
        "rules=@($r | ForEach-Object {@{sid=$_.IdentityReference.Value;"
        "rights=$_.FileSystemRights.ToString();inherited=$_.IsInherited;"
        "type=$_.AccessControlType.ToString()}})} | ConvertTo-Json -Depth 4"
    )
    # Pass the literal path through an environment variable, not shell interpolation.
    result = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            script.replace("$args[0]", "$env:PIPHI_ACL_TEST_PATH"),
        ],
        env={**os.environ, "PIPHI_ACL_TEST_PATH": str(path)},
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


def test_private_acl_survives_atomic_replacement_and_fresh_process(tmp_path: Path) -> None:
    path = tmp_path / "private" / "state.json"
    persistence.save_state({}, path)
    records = {
        "fixture": {
            "device_id": state._stable_id("ap", "fixture"),
            "tag_ids": [state._stable_id("tag", "fixture", "0011223344556677")],
            "last_good": {"ap_tag_count": 1, "ap_pending_transfer_count": 2},
            "inventory_initialized": True,
            "status": "available",
            "consecutive_failures": 0,
        }
    }
    persistence.save_state(records, path)
    assert "0011223344556677" not in path.read_text()
    for target in (path.parent, path):
        security = acl(target)
        assert security["owner"] == security["current"]
        assert security["protected"] is True
        assert security["rules"] == [
            {
                "sid": security["current"],
                "rights": "FullControl",
                "inherited": False,
                "type": "Allow",
            }
        ]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from pathlib import Path; import sys,json; "
                "from piphi_network_openepaperlink.persistence import load_state; "
                "print(json.dumps(load_state(Path(sys.argv[1]))))"
            ),
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == records


def test_directory_and_temporary_file_are_private_before_first_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from piphi_network_openepaperlink import windows_private

    path = tmp_path / "private" / "state.json"
    original = windows_private._stream
    checked = []

    def inspect_before_write(handle, *, write=False):
        if write:
            (temporary,) = path.parent.iterdir()
            assert temporary.stat().st_size == 0
            for target in (path.parent, temporary):
                security = acl(target)
                assert security["protected"] is True
                assert security["owner"] == security["current"]
                assert len(security["rules"]) == 1
                assert security["rules"][0]["sid"] == security["current"]
                assert security["rules"][0]["inherited"] is False
            checked.append(True)
        return original(handle, write=write)

    monkeypatch.setattr(windows_private, "_stream", inspect_before_write)
    persistence.save_state({}, path)
    assert checked == [True]


@pytest.mark.parametrize("directory", [False, True])
def test_unsafe_acl_is_rejected_without_repair_or_replacement(
    tmp_path: Path, directory: bool
) -> None:
    path = tmp_path / "private" / "state.json"
    persistence.save_state({}, path)
    target = path.parent if directory else path
    subprocess.run(
        ["icacls", str(target), "/grant", "*S-1-1-0:(R)"],
        check=True,
        capture_output=True,
    )
    before, security = path.read_bytes(), acl(target)
    for operation in (
        lambda: persistence.load_state(path),
        lambda: persistence.save_state({"replacement": {}}, path),
    ):
        with pytest.raises(PermissionError, match="owner-private"):
            operation()
    assert path.read_bytes() == before
    assert acl(target) == security


def test_existing_inherited_directory_is_not_adopted(tmp_path: Path) -> None:
    directory = tmp_path / "inherited"
    directory.mkdir()
    before = acl(directory)
    with pytest.raises(PermissionError, match="owner-private"):
        persistence.save_state({}, directory / "state.json")
    assert list(directory.iterdir()) == []
    assert acl(directory) == before


def test_real_handle_owner_check_rejects_a_different_expected_sid(tmp_path: Path) -> None:
    from piphi_network_openepaperlink import windows_private as private

    path = tmp_path / "private" / "state.json"
    persistence.save_state({}, path)
    # Compare the real file owner to Everyone without changing ownership or
    # requiring privileges. Keep the expected DACL as the real user's DACL, so
    # only the owner comparison can reject this handle.
    convert = private._bind(
        private.advapi,
        "ConvertStringSidToSidW",
        [private.w.LPCWSTR, private.c.POINTER(private.P)],
    )
    different_sid = private.P()
    private._check(convert("S-1-1-0", private.c.byref(different_sid)))
    try:
        with (
            private._identity() as (_, sid_text),
            private._handle(path) as handle,
            pytest.raises(PermissionError, match="owner-private"),
        ):
            private._verify(handle, different_sid, sid_text, False)
    finally:
        private._free(different_sid)
    assert persistence.load_state(path) == {}


def test_hardlinked_state_is_not_read_or_replaced(tmp_path: Path) -> None:
    path = tmp_path / "private" / "state.json"
    persistence.save_state({}, path)
    alias = tmp_path / "alias.json"
    os.link(path, alias)
    before = alias.read_bytes()
    for operation in (
        lambda: persistence.load_state(path),
        lambda: persistence.save_state({}, path),
    ):
        with pytest.raises(PermissionError, match="aliased"):
            operation()
    assert alias.read_bytes() == before


@pytest.mark.parametrize("ancestor", [False, True])
def test_junction_directory_or_ancestor_is_rejected(tmp_path: Path, ancestor: bool) -> None:
    path = tmp_path / "private" / "state.json"
    persistence.save_state({}, path)
    junction = tmp_path / "junction"
    target = tmp_path if ancestor else path.parent
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(target)],
        check=True,
        capture_output=True,
    )
    linked = junction / "private" / path.name if ancestor else junction / path.name
    try:
        for operation in (
            lambda: persistence.load_state(linked),
            lambda: persistence.save_state({}, linked),
        ):
            with pytest.raises(PermissionError, match="reparse"):
                operation()
    finally:
        junction.rmdir()
    assert persistence.load_state(path) == {}


def test_alternate_stream_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "private" / "state.json"
    persistence.save_state({}, path)
    stream = Path(str(path) + ":hidden")
    for operation in (
        lambda: persistence.load_state(stream),
        lambda: persistence.save_state({}, stream),
    ):
        with pytest.raises(PermissionError, match="alternate streams"):
            operation()
    assert persistence.load_state(path) == {}


def test_unsafe_state_is_not_reset_during_startup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "private" / "state.json"
    persistence.save_state({}, path)
    subprocess.run(
        ["icacls", str(path), "/grant", "*S-1-1-0:(R)"],
        check=True,
        capture_output=True,
    )
    monkeypatch.setenv("PIPHI_STATE_SNAPSHOT_PATH", str(path))
    import asyncio

    with pytest.raises(PermissionError, match="owner-private"):
        asyncio.run(state.restore_runtime_state())


def test_failed_replace_preserves_state_and_cleans_temporary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "private" / "state.json"
    persistence.save_state({}, path)
    before = path.read_bytes()

    def fail_replace(*_args):
        raise OSError("replace unavailable")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="replace unavailable"):
        persistence.save_state({}, path)
    assert path.read_bytes() == before
    assert list(path.parent.iterdir()) == [path]
