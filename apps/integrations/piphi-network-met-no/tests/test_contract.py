from __future__ import annotations

import json
import tomllib
from pathlib import Path

from piphi_network_met_no.contract import CAPABILITIES, COMMANDS, FALLBACK_ENTITY
from piphi_network_met_no.main import app
from piphi_network_met_no.provider import USER_AGENT
from piphi_network_met_no.settings import INTEGRATION_VERSION

ROOT = Path(__file__).parents[1]


def test_contract_catalog_manifest_and_runtime_are_synchronized() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    catalog = json.loads((ROOT / "capability-catalog.json").read_text())
    implemented = {row["id"] for row in catalog["capabilities"] if row["status"] == "implemented"}
    excluded = {row["id"] for row in catalog["excluded"]}
    behaviors = json.loads((ROOT / "src/behaviors.json").read_text())
    behavior_actions = {action["id"] for device in behaviors["devices"] for action in device["actions"]}
    assert implemented == set(CAPABILITIES) == set(manifest["capabilities"])
    assert excluded.isdisjoint(manifest["capabilities"])
    assert set(COMMANDS) == set(manifest["commands"]) == behavior_actions == {"refresh"}
    assert manifest["metadata"] == {"generator": "piphi-network-create", "scaffold_version": "0.4.0", "preset": "cloud-polling-api", "domain": "cloud-api", "preset_summary": "Cloud API starter with vendor endpoint and token-oriented configuration."}


def test_runtime_routes_and_governance() -> None:
    routes = set(app.openapi()["paths"])
    assert {"/health", "/diagnostics", "/config", "/config/sync", "/deconfigure", "/ui-config", "/entities", "/state", "/events", "/command"} <= routes
    manifest = json.loads((ROOT / "manifest.json").read_text())
    assert manifest["marketplace"]["quality_tier"] == "unrated"
    assert manifest["marketplace"]["governance"] == {"schema_version": 1, "publication_status": "draft", "rollout_percent": 0, "lifecycle_status": "active", "qualification": {"status": "unverified"}}
    container = manifest["runtime"]["linux"]["container"]
    assert container["read_only"] is True and container["privileged"] is False and container["cap_drop"] == ["ALL"]


def test_provider_identification_and_attribution_contract() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    readme = (ROOT / "README.md").read_text()

    assert USER_AGENT == f"piphi-network-met-no/{INTEGRATION_VERSION} https://github.com/PiPhi-io/piphi-apps"
    assert manifest["version"] == INTEGRATION_VERSION
    assert "Data from MET Norway" in readme
    assert "CC BY 4.0" in readme
    assert "No live-provider qualification is claimed" in readme


def test_manifest_declares_the_existing_runtime_entity() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    assert manifest["entities"] == [FALLBACK_ENTITY]
    assert set(FALLBACK_ENTITY["capabilities"]) == set(CAPABILITIES)
    assert len(FALLBACK_ENTITY["capabilities"]) == len(CAPABILITIES)


def test_forecast_arrays_use_core_read_only_capability_kind() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    for capability in ("hourly_forecast", "daily_forecast"):
        assert manifest["capabilities"][capability] == CAPABILITIES[capability]
        assert CAPABILITIES[capability] == {"kind": "sensor", "unit": "forecast[]"}


def test_cached_forecast_is_partial_offline_support() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    assert manifest["marketplace"]["offline_support"] == "partial"


def test_patch_release_metadata_is_synchronized() -> None:
    version = "0.1.3"
    manifest = json.loads((ROOT / "manifest.json").read_text())
    metadata = json.loads((ROOT / "piphi-app.json").read_text())
    native = json.loads((ROOT / "native-build.json").read_text())
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert manifest["version"] == INTEGRATION_VERSION == version
    assert project["project"]["version"] == metadata["packages"][0]["version"] == version
    assert native["package_version"] == version
    image = f"ghcr.io/piphi-io/piphi-network-met-no:{version}"
    assert manifest["image"] == manifest["runtime"]["linux"]["container"]["image"] == image
    assert f"ARG RELEASE_VERSION={version}" in (ROOT / "Dockerfile").read_text()
