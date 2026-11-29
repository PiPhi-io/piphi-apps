from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_release_contracts_and_governance_are_exact() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    app = json.loads((ROOT / "piphi-app.json").read_text())
    assert manifest["version"] == app["packages"][0]["version"] == "0.1.3"
    assert manifest["image"] == "ghcr.io/piphi-io/piphi-network-shelly:0.1.3"
    assert manifest["marketplace"]["category"] == "energy"
    assert app["packages"][0]["artifact"]["platforms"] == ["linux/amd64", "linux/arm64"]
    governance = manifest["marketplace"]["governance"]
    assert governance == {
        "schema_version": 1,
        "publication_status": "draft",
        "rollout_percent": 0,
        "lifecycle_status": "active",
        "qualification": {"status": "unverified"},
    }
    assert manifest["marketplace"]["quality_tier"] == "unrated"
    score = json.loads((ROOT / "software-readiness.json").read_text())
    assert score["rubric_id"] == "piphi-software-readiness-v1"
    assert score["qualification"]["physical_live"] == "unverified"


def test_container_is_non_root_read_only_and_no_nested_workflow() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    container = manifest["runtime"]["linux"]["container"]
    assert container["privileged"] is False
    assert container["read_only"] is True
    assert container["cap_drop"] == ["ALL"]
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "ARG RELEASE_VERSION=0.1.3" in dockerfile
    assert "org.opencontainers.image.version=$RELEASE_VERSION" in dockerfile
    assert "org.opencontainers.image.revision=$SOURCE_REVISION" in dockerfile
    assert "USER 10001:10001" in dockerfile
    app = json.loads((ROOT / "piphi-app.json").read_text())
    commands = app["ci"]["commands"]
    assert any("--cov-branch" in command and "--cov-fail-under=90" in command for command in commands)
    assert "pdm run python scripts/validate_coverage.py" in commands
    assert "pdm run python scripts/validate_software_readiness.py" in commands
    assert not (ROOT / ".github" / "workflows").exists()


def test_catalog_manifest_behavior_command_sync() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    catalog = json.loads((ROOT / "capability-matrix.json").read_text())
    behaviors = json.loads((ROOT / "src" / "behaviors.json").read_text())
    actions = {item["id"] for item in catalog["actions"] if item["status"] == "implemented"}
    behavior_actions = {item["id"] for item in behaviors["devices"][0]["actions"]}
    assert actions == set(manifest["commands"]) == behavior_actions == {"refresh", "set_switch"}
    excluded = {item["type"] for item in catalog["components"] if item["status"] == "excluded"}
    assert not (excluded & set(manifest["capabilities"]))
