from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest

from piphi_network_octopus_energy import state
from piphi_network_octopus_energy.main import app
from piphi_network_octopus_energy.persistence import RuntimeStore
from piphi_network_octopus_energy.schemas import DeviceConfig
from piphi_network_octopus_energy.tariffs import TariffRates

ROOT = Path(__file__).parents[1]
EXPECTED_GOVERNANCE = {
    "schema_version": 1,
    "publication_status": "draft",
    "rollout_percent": 0,
    "lifecycle_status": "active",
    "qualification": {"status": "unverified"},
}


def test_quality_evidence_is_executable_unrated_and_not_certification() -> None:
    ledger = json.loads((ROOT / "quality-scale.yaml").read_text())
    manifest = json.loads((ROOT / "manifest.json").read_text())
    assert manifest["marketplace"]["quality_tier"] == "unrated"
    assert ledger["certification_claim"] is False
    assert "not Home Assistant certification" in ledger["claim"]
    for rule in ledger["rules"].values():
        assert rule["status"] in {"done", "exempt"}
        for evidence in rule.get("evidence", []):
            assert (ROOT / evidence).exists(), evidence
    parity = (ROOT / "docs/parity-evidence.md").read_text()
    assert "not Home Assistant certification" in parity
    assert "draft" in parity and "0%" in parity and "unrated" in parity


def test_governance_scope_and_container_contract_are_exact() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    assert manifest["marketplace"]["governance"] == EXPECTED_GOVERNANCE
    assert manifest["marketplace"]["quality_tier"] == "unrated"
    assert set(manifest["commands"]) == {"refresh"}
    container = manifest["runtime"]["linux"]["container"]
    assert container["read_only"] is True
    assert container["privileged"] is False
    assert container["cap_drop"] == ["ALL"]
    catalog = json.loads((ROOT / "capability-catalog.json").read_text())
    excluded = next(group for group in catalog["groups"] if group["id"] == "unsupported-octopus-products")
    assert {"accounts", "billing", "smart meters", "standing charges", "gas", "export", "multi-register tariffs"} <= set(excluded["scope"])


@pytest.mark.anyio
async def test_routes_fail_closed_except_health(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "expected-token")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.get("/health")).status_code == 200
        for path in ("/state", "/entities", "/events", "/diagnostics", "/ui-config", "/docs", "/openapi.json"):
            assert (await client.get(path)).status_code == 401, path
        assert (await client.post("/config", json={})).status_code == 401
        assert (await client.post("/command", json={})).status_code == 401
        headers = {"X-PiPhi-Integration-Token": "expected-token"}
        assert (await client.get("/diagnostics", headers=headers)).status_code == 200


@pytest.mark.anyio
async def test_diagnostics_do_not_expose_config_values(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch(*_args, **_kwargs):
        return TariffRates(12.5, None, "2026-11-28T12:30:00+00:00", "2026-11-28T12:00:00+00:00", fetched_at="2026-11-28T12:15:00+00:00")

    monkeypatch.setattr(state, "fetch_rates", fake_fetch)
    await state.apply_config(DeviceConfig(id="diagnostic-id", alias="private alias", product_code="AGILE-FLEX-22-11-25", tariff_code="E-1R-AGILE-FLEX-22-11-25-A"))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        rendered = (await client.get("/diagnostics")).text
    assert "diagnostic-id" in rendered
    assert "private alias" not in rendered
    assert "AGILE-FLEX" not in rendered


def test_persistence_is_atomic_private_and_rejects_permissive_files(
    tmp_path: Path,
) -> None:
    path = tmp_path / "private" / "runtime.json"
    store = RuntimeStore(path)
    store.save({"one": {"config": {}, "state": {}}})
    if os.name == "nt":
        from piphi_network_octopus_energy.windows_private import read_private

        assert json.loads(read_private(path))["entries"]["one"]
    else:
        assert path.stat().st_mode & 0o077 == 0
    assert store.load()["entries"]["one"]
    if os.name == "nt":
        import subprocess

        subprocess.run(
            ["icacls", str(path), "/grant", "*S-1-1-0:(R)"],
            check=True,
            capture_output=True,
        )
    else:
        path.chmod(0o644)
    with pytest.raises(PermissionError):
        store.load()


def test_task_config_and_concurrency_bounds_are_explicit() -> None:
    assert state.MAX_CONFIGS == 32
    assert state.MAX_CONCURRENT_REFRESHES == 4
    assert state.MAX_BACKGROUND_TASKS == 32
