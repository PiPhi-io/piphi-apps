from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
WORKFLOW = ROOT.parents[2] / ".github" / "workflows" / "release-app.yml"


def _release_module():
    path = ROOT / "scripts" / "qualify_release_image.py"
    spec = importlib.util.spec_from_file_location("knx_release_qualifier", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_exact_release_metadata_contract() -> None:
    module = _release_module()
    inspected = {
        "Config": {
            "User": "piphi",
            "Labels": {
                "org.opencontainers.image.source": module.SOURCE,
                "org.opencontainers.image.revision": "abc123",
                "org.opencontainers.image.version": "0.2.5",
                "io.piphi.contract.manifest-sha256": "manifest",
                "io.piphi.contract.behaviors-sha256": "behaviors",
            },
            "Healthcheck": {"Test": ["CMD", "python", "-c", "http://127.0.0.1:{runtime_port()}/ready"]},
        }
    }
    module.validate_image_metadata(
        inspected,
        version="0.2.5",
        revision="abc123",
        manifest_sha256="manifest",
        behaviors_sha256="behaviors",
    )
    for field in ("User", "Labels", "Healthcheck"):
        broken = json.loads(json.dumps(inspected))
        broken["Config"][field] = {} if field != "User" else "root"
        with pytest.raises(AssertionError):
            module.validate_image_metadata(
                broken,
                version="0.2.5",
                revision="abc123",
                manifest_sha256="manifest",
                behaviors_sha256="behaviors",
            )


def test_shared_release_workflow_has_knx_exact_image_and_attestation_gates() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "Build and qualify KNX release candidate" in workflow
    assert "Qualify immutable published KNX image" in workflow
    assert "Verify KNX OCI attestations" in workflow
    assert "resume_digest:" in workflow
    assert "if: inputs.resume_digest == ''" in workflow
    assert 'test "$actual_digest" = "$RESUME_DIGEST"' in workflow
    assert "@${{ steps.artifact.outputs.digest }}" in workflow
    assert "scripts/qualify_release_image.py" in workflow
    assert "gh attestation verify" in workflow
    assert "imagetools inspect" in workflow


def test_release_version_and_governance_contract_are_exact() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    app_metadata = json.loads((ROOT / "piphi-app.json").read_text(encoding="utf-8"))
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    settings = (ROOT / "src" / "piphi_network_knx" / "settings.py").read_text(
        encoding="utf-8"
    )
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    versions = {
        manifest["version"],
        app_metadata["packages"][0]["version"],
        re.search(r'(?m)^version = "([^"]+)"$', pyproject).group(1),  # type: ignore[union-attr]
        re.search(r'INTEGRATION_VERSION = "([^"]+)"', settings).group(1),  # type: ignore[union-attr]
        re.search(r'ARG RELEASE_VERSION=([^\n]+)', dockerfile).group(1),  # type: ignore[union-attr]
    }
    assert versions == {"0.2.5"}
    assert manifest["image"] == "ghcr.io/piphi-io/piphi-network-knx:0.2.5"
    assert manifest["runtime"]["linux"]["container"]["image"] == manifest["image"]
    assert manifest["marketplace"]["quality_tier"] == "unrated"
    assert manifest["marketplace"]["governance"] == {
        "schema_version": 1,
        "publication_status": "draft",
        "rollout_percent": 0,
        "lifecycle_status": "active",
        "qualification": {"status": "unverified"},
    }
