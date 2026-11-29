from __future__ import annotations

import json
from pathlib import Path

from piphi_network_ipp.contract import CAPABILITIES, COMMANDS, CONFIG_SCHEMA, REQUIRED_ENDPOINTS
from piphi_network_ipp.main import app

ROOT = Path(__file__).parents[1]
REPOSITORY = ROOT.parents[2]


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


def test_software_readiness_score_recomputes_from_shared_rubric() -> None:
    rubric = json.loads(
        (REPOSITORY / "docs" / "software-readiness-rubric.json").read_text()
    )
    evidence = json.loads((ROOT / "software-readiness.json").read_text())
    criteria = {
        criterion["id"]: criterion
        for category in rubric["categories"]
        for criterion in category["criteria"]
    }
    claims = {claim["id"]: claim for claim in evidence["criteria"]}

    assert rubric["total_points"] == 100
    assert sum(category["points"] for category in rubric["categories"]) == 100
    assert set(claims) == set(criteria)
    assert all(
        sum(item["points"] for item in category["criteria"]) == category["points"]
        for category in rubric["categories"]
    )
    for criterion_id, claim in claims.items():
        maximum = criteria[criterion_id]["points"]
        assert claim["status"] in {"awarded", "not_awarded"}
        assert claim["points"] == (maximum if claim["status"] == "awarded" else 0)
        if claim["status"] == "awarded":
            assert claim["evidence"]
    assert sum(claim["points"] for claim in claims.values()) == evidence["claimed_score"]
    assert evidence["qualification"]["physical_live"] == "unverified"


def test_release_readiness_record_is_exact_and_keeps_qualification_unverified() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    assessment = json.loads((ROOT / "software-readiness.json").read_text())
    release = json.loads(
        (ROOT / "docs" / "software-readiness-0.1.1.json").read_text()
    )

    assert assessment["claimed_score"] == release["software_readiness_score"] == 100
    assert release["version"] == manifest["version"]
    assert release["release"]["image"].endswith(
        "@" + release["release"]["index_digest"]
    )
    assert set(release["release"]["platform_manifests"]) == {
        "linux/amd64",
        "linux/arm64",
    }
    assert release["exact_image_smoke"]["passed"] is True
    assert all(release["exact_image_smoke"]["checks"].values())
    assert release["released_cli"]["fallback_used"] is False
    assert release["registry"]["governance"] == manifest["marketplace"]["governance"]
    assert release["registry"]["quality_tier"] == "unrated"
    assert release["qualification"]["physical_live"] == "unverified"
