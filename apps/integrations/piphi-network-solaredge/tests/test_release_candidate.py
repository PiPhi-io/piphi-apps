from __future__ import annotations

import json
import tomllib
from pathlib import Path

from solar_edge.settings import INTEGRATION_VERSION

ROOT = Path(__file__).parents[1]
MONOREPO = ROOT.parents[2]


def test_release_versions_image_and_managed_package_are_synchronized() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    app = json.loads((ROOT / "piphi-app.json").read_text())
    version = project["project"]["version"]
    assert version == manifest["version"] == INTEGRATION_VERSION == "0.3.1"
    assert app["packages"][1]["version"] == version
    assert manifest["image"] == f"ghcr.io/piphi-io/piphi-network-solaredge:{version}"
    assert manifest["runtime"]["linux"]["container"]["image"] == manifest["image"]
    assert app["ci"]["enforcement"] == "full"
    assert app["ci"]["build_container"] is True


def test_container_contract_is_non_root_read_only_compatible_and_labeled() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "USER piphi" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "VOLUME [\"/var/lib/piphi\"]" in dockerfile
    assert "io.piphi.manifest.sha256" in dockerfile
    assert "io.piphi.behaviors.sha256" in dockerfile
    assert "ARG RELEASE_VERSION=0.3.1" in dockerfile
    assert "ARG SOURCE_REVISION=unknown" in dockerfile
    assert "org.opencontainers.image.version=$RELEASE_VERSION" in dockerfile
    assert "org.opencontainers.image.revision=$SOURCE_REVISION" in dockerfile
    assert "/tmp" not in dockerfile


def test_capability_catalog_accounts_for_manifest_contract() -> None:
    catalog = json.loads((ROOT / "docs" / "capability-catalog.json").read_text())
    manifest = json.loads((ROOT / "manifest.json").read_text())
    rows = {row["id"]: row for row in catalog["capabilities"]}
    assert set(manifest["capabilities"]) <= rows.keys()
    assert all(rows[capability]["status"] == "implemented" for capability in manifest["capabilities"])


def test_governance_claims_remain_exactly_preserved() -> None:
    marketplace = json.loads((ROOT / "manifest.json").read_text())["marketplace"]
    assert marketplace["quality_tier"] == "bronze"
    assert marketplace["governance"] == {
        "schema_version": 1,
        "publication_status": "stable",
        "rollout_percent": 100,
        "lifecycle_status": "active",
        "qualification": {"status": "unverified"},
    }


def test_release_workflow_builds_immutable_multi_arch_attested_images() -> None:
    workflow = (MONOREPO / ".github" / "workflows" / "release-app.yml").read_text()
    app = json.loads((ROOT / "piphi-app.json").read_text())
    assert app["packages"][1]["artifact"]["platforms"] == ["linux/amd64", "linux/arm64"]
    assert "platforms: ${{ needs.plan.outputs.platforms }}" in workflow
    assert "provenance: mode=max" in workflow
    assert "sbom: true" in workflow
    assert "actions/attest-build-provenance" in workflow


def test_no_v1_dependency_or_contract_is_shipped() -> None:
    searchable = [ROOT / "pyproject.toml", ROOT / "manifest.json"] + list((ROOT / "src").rglob("*.py"))
    rendered = "\n".join(path.read_text() for path in searchable)
    assert "api_key" not in rendered
    assert "monitoringapi.solaredge.com/site" not in rendered
    assert '"solaredge>=' not in rendered
