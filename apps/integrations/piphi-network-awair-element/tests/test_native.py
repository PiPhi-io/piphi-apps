import os
from pathlib import Path

import pytest

from com_piphi_await_element.native import configure_environment


@pytest.fixture
def native_env(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPHI_AWAIR_NATIVE_PULL_ONLY", "false")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-native-token")
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    for name in ("PIPHI_AUTOMATION_LEDGER_PATH", "PIPHI_CONFIG_SNAPSHOT_PATH"):
        monkeypatch.setenv(name, str(tmp_path / "state" / name))
    return tmp_path


def test_native_state_paths_and_default_port(native_env):
    assert configure_environment() == 3665
    assert os.environ["PIPHI_AWAIR_NATIVE_PULL_ONLY"] == "true"
    assert (native_env / "state").is_dir()


def test_native_assigned_port(native_env, monkeypatch):
    monkeypatch.setenv("PORT", "49001")
    assert configure_environment() == 49001


@pytest.mark.parametrize("value", ["0", "-1", "65536", "not-a-port"])
def test_native_invalid_port(native_env, monkeypatch, value):
    monkeypatch.setenv("PORT", value)
    with pytest.raises(ValueError, match="PORT"):
        configure_environment()


def test_native_requires_token(native_env, monkeypatch):
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
    with pytest.raises(ValueError, match="TOKEN"):
        configure_environment()


def test_native_rejects_auth_bypass(native_env, monkeypatch):
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    with pytest.raises(ValueError, match="unauthenticated"):
        configure_environment()


def test_native_default_state_is_outside_bundle(native_env, monkeypatch):
    for name in ("PIPHI_AUTOMATION_LEDGER_PATH", "PIPHI_CONFIG_SNAPSHOT_PATH"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("LOCALAPPDATA", str(native_env))
    monkeypatch.setenv("XDG_STATE_HOME", str(native_env))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: native_env))
    configure_environment()
    path = Path(os.environ["PIPHI_CONFIG_SNAPSHOT_PATH"])
    assert path.is_relative_to(native_env)
    assert path.parent.is_dir()
