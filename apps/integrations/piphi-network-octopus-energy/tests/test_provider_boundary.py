import json
import os
from unittest.mock import Mock

import httpx
import pytest

from piphi_network_octopus_energy import state
from piphi_network_octopus_energy.app import create_app
from piphi_network_octopus_energy.main import app
from piphi_network_octopus_energy.schemas import DeviceConfig

CONFIG = DeviceConfig(id="ordinary", product_code="AGILE-FLEX-22-11-25",
                      tariff_code="E-1R-AGILE-FLEX-22-11-25-A")
LEGACY = "PIPHI_OCTOPUS_FAKE_API"


@pytest.mark.anyio
async def test_legacy_cannot_supply_tariffs(monkeypatch):
    monkeypatch.setenv(LEGACY, "release-qualification-v1")
    monkeypatch.setattr(state, "fetch_rates", lambda *a, **kw: pytest.fail("provider called"))
    with pytest.raises(RuntimeError, match=LEGACY):
        result = await state._fetch(CONFIG, state.UTC_NOW())
        pytest.fail(f"fabricated {result}")


@pytest.mark.anyio
@pytest.mark.parametrize("selection", ["release-qualification-v1", "unknown", ""])
async def test_legacy_rejected_before_startup_restore_and_http(monkeypatch, selection):
    from piphi_network_octopus_energy.tariffs import fetch_rates

    monkeypatch.setenv(LEGACY, selection)
    monkeypatch.setattr(state, "_store", lambda: pytest.fail("store accessed"))
    with pytest.raises(RuntimeError, match=LEGACY):
        create_app()
    with pytest.raises(RuntimeError, match=LEGACY):
        async with app.router.lifespan_context(app):
            pytest.fail("started")
    with pytest.raises(RuntimeError, match=LEGACY):
        state.restore_persisted_state()
    with pytest.raises(RuntimeError, match=LEGACY):
        await fetch_rates(CONFIG.product_code, CONFIG.tariff_code,
                          transport=httpx.MockTransport(lambda _: pytest.fail("HTTP attempted")))


def test_v1_config_survives_without_unverifiable_rates(monkeypatch):
    store = state._store()
    store.path.write_text(json.dumps({"schema_version": 1, "entries": {
        "ordinary": {"config": CONFIG.model_dump(mode="json"),
                     "state": {"current_rate": 12.5, "next_rate": 18.25}}
    }}))
    store.path.chmod(0o600)
    if os.name == "nt":
        store.path = Mock(wraps=store.path)
        store.path.stat = Mock(return_value=Mock(st_mode=0o600))
    monkeypatch.setattr(state, "_store", lambda: store)
    assert state.restore_persisted_state() == 1
    assert state.registry.get("ordinary")["region"] == "A"
    assert state._state_for("ordinary") == {}


@pytest.mark.anyio
async def test_test_flag_cannot_open_routes(monkeypatch):
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/state")).status_code == 503
