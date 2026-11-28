from __future__ import annotations

import json
from pathlib import Path

from scripts.check_release import validate_release

ROOT = Path(__file__).parents[1]
BRONZE_RULES = {
    "action-setup", "appropriate-polling", "brands", "common-modules", "config-flow",
    "config-flow-test-coverage", "dependency-transparency", "docs-actions", "docs-conditions",
    "docs-high-level-description", "docs-installation-instructions", "docs-removal-instructions",
    "docs-triggers", "entity-event-setup", "entity-unique-id", "has-entity-name", "runtime-data",
    "test-before-configure", "test-before-setup", "unique-config-entry",
}


def read_json(path: str) -> dict:
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def test_bronze_mapping_is_complete_concrete_and_not_a_certification_claim() -> None:
    quality = read_json("quality-scale.yaml")
    manifest = read_json("src/manifest.json")
    assert quality["target_tier"] == manifest["marketplace"]["quality_tier"] == "bronze"
    assert "not Home Assistant certification" in quality["qualification"]
    assert set(quality["rules"]) == BRONZE_RULES
    for rule in quality["rules"].values():
        assert rule["status"] in {"done", "exempt"}
        if rule["status"] == "done":
            assert rule.get("evidence")
            for evidence in rule["evidence"]:
                assert (ROOT / evidence.split("#", 1)[0]).exists(), evidence
        else:
            assert rule.get("comment")


def test_capability_catalog_agrees_with_manifest_and_behaviors() -> None:
    catalog = read_json("capability-catalog.json")["capabilities"]
    manifest = read_json("src/manifest.json")
    behaviors = read_json("src/behaviors.json")
    actions = {item["id"] for item in catalog if item["status"] == "implemented" and item["kind"] == "action"}
    assert actions == set(manifest["commands"])
    assert actions == {item["id"] for item in behaviors["devices"][0]["actions"]}
    advertised = set(manifest["commands"]) | set(manifest["capabilities"])
    for item in catalog:
        if item["status"] in {"planned", "excluded"}:
            assert item["id"] not in advertised


def test_exact_release_contract_and_governance_are_locked() -> None:
    assert validate_release("v0.3.0") == []
    manifest = read_json("src/manifest.json")
    governance = manifest["marketplace"]["governance"]
    assert manifest["marketplace"]["quality_tier"] == "bronze"
    assert governance == {
        "schema_version": 1,
        "publication_status": "stable",
        "rollout_percent": 100,
        "lifecycle_status": "active",
        "qualification": {"status": "unverified"},
    }
    schema = manifest["config"]["schema"]
    rendered = json.dumps(schema).lower()
    assert "access_token" not in rendered and '"vin"' not in rendered
    container = manifest["runtime"]["linux"]["container"]
    assert container["read_only"] is True
    assert container["privileged"] is False
    assert container["cap_drop"] == ["ALL"]


def test_fixture_provenance_and_simulator_live_boundary_are_explicit() -> None:
    provenance = read_json("tests/fixtures/provenance.json")
    assert provenance["fixtures_are_synthetic"] is True
    assert provenance["live_account_or_vehicle"] is False
    owners = {item["owner"] for item in provenance["sources"]}
    assert owners == {"Tesla", "Home Assistant"}
    assert "76823177f8d296dbbf017fe59627757b695e71d5" in json.dumps(provenance)


def test_image_contract_is_non_root_locked_and_release_qualified() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "USER piphi" in dockerfile
    assert "--require-hashes" in dockerfile
    assert 'VOLUME ["/var/lib/piphi/tesla-ev"]' in dockerfile
    qualifier = (ROOT / "scripts/qualify_release_image.py").read_text()
    for flag in ('"--network", "none"', '"--read-only"', '"--tmpfs"'):
        assert flag in qualifier


def test_versioned_experience_matches_runtime() -> None:
    manifest = read_json("src/manifest.json")
    experience = read_json("experiences/vehicle/package.source.json")
    assert experience["identity"]["version"] == manifest["version"]
