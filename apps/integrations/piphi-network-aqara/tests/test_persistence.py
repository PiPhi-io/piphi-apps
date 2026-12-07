from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import httpx
import pytest

from piphi_network_aqara import runtime
from piphi_network_aqara.lifespan import startup_sync
from piphi_network_aqara.persistence import AqaraConfigStore


def test_private_configs_survive_atomic_replacement_and_restart(tmp_path: Path) -> None:
    path = tmp_path / "private" / "configs.json"
    store = AqaraConfigStore(path)
    assert store.load() == {}
    assert not path.parent.exists()
    store.save({"fixture": {"access_token": "fixture-first"}})
    store.save({"fixture": {"access_token": "fixture-rotated"}})
    assert AqaraConfigStore(path).load() == {"fixture": {"access_token": "fixture-rotated"}}
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize("unsafe_directory", [False, True] if os.name == "nt" else [False])
def test_unsafe_existing_state_is_not_adopted(tmp_path: Path, unsafe_directory: bool) -> None:
    path = tmp_path / "private" / "configs.json"
    store = AqaraConfigStore(path)
    store.save({"fixture": {"unchanged": True}})
    target = path.parent if unsafe_directory else path
    if os.name == "nt":
        subprocess.run(
            ["icacls", str(target), "/grant", "*S-1-1-0:(R)"],
            check=True, capture_output=True,
        )
    else:
        target.chmod(0o755 if unsafe_directory else 0o644)
    original = path.read_bytes()
    for operation in (store.load, lambda: store.save({"replacement": {}})):
        with pytest.raises(PermissionError):
            operation()
    assert path.read_bytes() == original


def test_failed_replace_preserves_configs_and_removes_own_temporary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "private" / "configs.json"
    store = AqaraConfigStore(path)
    store.save({"original": {}})

    def fail_replace(*_args):
        raise OSError("fixture replacement failure")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="fixture replacement failure"):
        store.save({"replacement": {}})
    assert AqaraConfigStore(path).load() == {"original": {}}
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.asyncio
async def test_startup_restores_nonempty_private_configs_without_core(
    fake_cloud_client, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    fake_cloud_client.devices["fixture-device"] = runtime.AqaraCloudDevice(
        "fixture-device", "Fixture sensor", "fixture-model",
    )
    config = runtime.AqaraCloudConfig(
        id="fixture-config", region="us", app_id="fixture-app", key_id="fixture-key",
        app_key="fixture-secret", access_token="fixture-access", refresh_token="fixture-refresh",
        open_id="fixture-account", did="fixture-device",
    )
    await runtime.apply_config(config)
    path = runtime.config_store.path
    await runtime.reset_runtime_state()
    assert runtime.registry.ids() == []
    runtime.config_store = AqaraConfigStore(path)
    monkeypatch.setenv("PIPHI_RUNTIME_CONFIG_SNAPSHOT_PATH", str(tmp_path / "absent-snapshot.json"))

    def reject_network(_request):
        raise AssertionError("No Core or provider requests are allowed")

    async with httpx.AsyncClient(transport=httpx.MockTransport(reject_network)) as core_client:
        await startup_sync(runtime.runtime, core_client)
    restored = runtime.registry.get("fixture-config")
    assert restored is not None
    assert restored["access_token"] == config.access_token
    assert restored["refresh_token"] == config.refresh_token
    assert restored["did"] == config.did
    assert "fixture-config" in runtime.poll_tasks


if os.name == "nt":
    def test_windows_write_is_owner_private_before_secret_bytes(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from piphi_network_aqara import windows_private

        original_stream = windows_private._stream
        checked = []

        def checked_stream(handle, *, write=False):
            if write:
                # Query the real handle ACL before allowing the write stream.
                with windows_private._identity() as (sid, text):
                    windows_private._verify(handle, sid, text, False)
                checked.append(True)
            return original_stream(handle, write=write)

        monkeypatch.setattr(windows_private, "_stream", checked_stream)
        store = AqaraConfigStore(tmp_path / "private" / "configs.json")
        store.save({"fixture": {"access_token": "fixture-only"}})
        assert checked == [True]
        assert store.load() == {"fixture": {"access_token": "fixture-only"}}

    def test_windows_inherited_directory_is_not_repaired(tmp_path: Path) -> None:
        directory = tmp_path / "existing"
        directory.mkdir()
        with pytest.raises(PermissionError, match="owner-private"):
            AqaraConfigStore(directory / "configs.json").save({})
        assert list(directory.iterdir()) == []

    @pytest.mark.parametrize("alias_type", ["hardlink", "junction", "stream"])
    def test_windows_aliases_do_not_expose_or_replace_configs(
        tmp_path: Path, alias_type: str,
    ) -> None:
        path = tmp_path / "private" / "configs.json"
        store = AqaraConfigStore(path)
        store.save({"original": {}})
        junction = None
        if alias_type == "hardlink":
            alias = path.with_name("alias.json")
            os.link(path, alias)
        elif alias_type == "junction":
            junction = tmp_path / "junction"
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(junction), str(path.parent)],
                check=True, capture_output=True,
            )
            alias = junction / path.name
        else:
            alias = Path(str(path) + ":hidden")
        try:
            aliased = AqaraConfigStore(alias)
            for operation in (aliased.load, lambda: aliased.save({"replacement": {}})):
                with pytest.raises(PermissionError):
                    operation()
            assert json.loads(path.read_text())["configs"] == {"original": {}}
        finally:
            if junction:
                junction.rmdir()
