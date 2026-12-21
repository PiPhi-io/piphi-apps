import importlib
import sys

import pytest

from piphi_network_tesla_ev.oauth import OAuthError, OAuthSettings


@pytest.mark.parametrize("scenario", ["release-qualification-v1", "unknown", ""])
def test_legacy_fleet_setting_stops_startup_before_state_access(monkeypatch, tmp_path, scenario):
    root = tmp_path / "unopened"
    monkeypatch.setenv("PIPHI_TESLA_FAKE_FLEET", scenario)
    monkeypatch.setenv("PIPHI_TESLA_DATA_DIR", str(root))
    monkeypatch.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(root / "ledger.sqlite3"))
    monkeypatch.delitem(sys.modules, "piphi_network_tesla_ev")
    monkeypatch.delitem(sys.modules, "piphi_network_tesla_ev.app")
    with pytest.raises(RuntimeError, match="PIPHI_TESLA_FAKE_FLEET"):
        importlib.import_module("piphi_network_tesla_ev")
    assert not root.exists()


def test_legacy_setting_cannot_enable_http_redirect(monkeypatch):
    monkeypatch.setenv("PIPHI_TESLA_FAKE_FLEET", "release-qualification-v1")
    monkeypatch.setenv("PIPHI_TESLA_REDIRECT_URI", "http://fixture.invalid/callback")
    with pytest.raises(OAuthError, match="invalid_redirect_uri"):
        OAuthSettings.from_env()
