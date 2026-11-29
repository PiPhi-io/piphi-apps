from __future__ import annotations

import json
from pathlib import Path

from piphi_network_ipp.contract import CAPABILITIES, COMMANDS, CONFIG_SCHEMA, REQUIRED_ENDPOINTS
from piphi_network_ipp.main import app

ROOT = Path(__file__).parents[1]


def test_runtime_implements_only_the_frozen_routes() -> None:
    routes = set(app.openapi()["paths"])
    expected = {"/health", "/diagnostics", "/discover", "/config", "/config/sync", "/deconfigure", "/deconfigure/{config_id}", "/ui-config", "/entities", "/state", "/contract", "/events", "/command"}
    assert expected <= routes
    assert not any("print" in path or "job" in path or "scan" in path for path in routes)
    assert REQUIRED_ENDPOINTS == ["health", "entities", "command", "config", "ui_config"]
    assert set(COMMANDS) == {"refresh"}


def test_catalog_manifest_runtime_and_governance_agree() -> None:
    catalog = json.loads((ROOT / "capability-catalog.json").read_text())
    manifest = json.loads((ROOT / "manifest.json").read_text())
    implemented = {cap for entry in catalog["entries"] if entry["status"] == "implemented" for cap in entry["capabilities"]}
    nonimplemented = {cap for entry in catalog["entries"] if entry["status"] != "implemented" for cap in entry["capabilities"]}
    assert implemented == set(CAPABILITIES) == set(manifest["capabilities"])
    assert not nonimplemented & set(manifest["capabilities"])
    assert manifest["marketplace"]["quality_tier"] == "unrated"
    assert manifest["marketplace"]["governance"] == {"schema_version": 1, "publication_status": "draft", "rollout_percent": 0, "lifecycle_status": "active", "qualification": {"status": "unverified"}}
    assert manifest["metadata"]["requested_cli_package"] == "@piphi-network/cli@0.6.0"


def test_editable_config_and_examples_match_the_runtime_contract() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    editable = set(manifest["config"]["editable_fields"])
    assert editable <= set(CONFIG_SCHEMA["schema"]["properties"])

    entity_example = json.loads((ROOT / "examples/entity-response.json").read_text())
    assert set(entity_example["capabilities"]) == set(CAPABILITIES)
    assert entity_example["commands"] == COMMANDS
    assert set(entity_example["entities"][0]["capabilities"]) == set(CAPABILITIES)
