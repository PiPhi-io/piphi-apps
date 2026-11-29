from __future__ import annotations

import json
from pathlib import Path

from piphi_network_wled.contract import CAPABILITIES, COMMANDS

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = ROOT.parents[2]


def test_catalog_is_unique_and_contract_representations_agree() -> None:
    catalog = json.loads((ROOT / "capability-catalog.json").read_text())["entries"]
    manifest = json.loads((ROOT / "manifest.json").read_text())
    behaviors = json.loads((ROOT / "src" / "behaviors.json").read_text())
    identifiers = [item["id"] for item in catalog]
    assert len(identifiers) == len(set(identifiers))
    implemented = {item["id"] for item in catalog if item["status"] == "implemented"}
    excluded = {item["id"] for item in catalog if item["status"] == "excluded"}
    assert implemented == set(CAPABILITIES) == set(manifest["capabilities"])
    assert excluded.isdisjoint(manifest["capabilities"])
    action_ids = {item["id"] for item in behaviors["devices"][0]["actions"]}
    assert action_ids == set(COMMANDS) == set(manifest["commands"])


def test_exact_release_contract_and_governance() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    app = json.loads((ROOT / "piphi-app.json").read_text())
    package = app["packages"][0]
    assert manifest["version"] == package["version"] == "0.1.1"
    assert manifest["image"] == "ghcr.io/piphi-io/piphi-network-wled:0.1.1"
    assert manifest["runtime"]["linux"]["container"]["image"] == manifest["image"]
    assert package["artifact"]["platforms"] == ["linux/amd64", "linux/arm64"]
    governance = manifest["marketplace"]["governance"]
    assert governance == {
        "schema_version": 1,
        "publication_status": "draft",
        "rollout_percent": 0,
        "lifecycle_status": "active",
        "qualification": {"status": "unverified"},
    }
    assert manifest["marketplace"]["quality_tier"] == "unrated"


def test_software_readiness_score_recomputes_from_shared_rubric() -> None:
    rubric = json.loads((REPOSITORY / "docs" / "software-readiness-rubric.json").read_text())
    evidence = json.loads((ROOT / "software-readiness.json").read_text())
    criteria = {
        criterion["id"]: criterion for category in rubric["categories"] for criterion in category["criteria"]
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
    assert evidence["claimed_score"] >= 90
    assert evidence["qualification"]["physical_live"] == "unverified"

    release = json.loads((ROOT / "docs" / "software-readiness-0.1.1.json").read_text())
    assert release["software_readiness_score"] == evidence["claimed_score"]
    assert release["release"]["index_digest"] == release["registry"]["image_digest"]
    assert all(release["exact_image_smoke"]["checks"].values())
    assert release["released_cli"]["fallback_used"] is False
    assert len(release["released_cli"]["passed_commands"]) == 6
    assert release["registry"]["governance"] == {
        "schema_version": 1,
        "publication_status": "draft",
        "rollout_percent": 0,
        "lifecycle_status": "active",
        "qualification": {"status": "unverified"},
    }
