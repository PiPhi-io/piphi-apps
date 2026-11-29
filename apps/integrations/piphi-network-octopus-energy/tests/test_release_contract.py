from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("octopus_verify", ROOT / "scripts/verify_published_image.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_release_checker():
    spec = importlib.util.spec_from_file_location("octopus_release", ROOT / "scripts/check_release.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_exact_release_contract() -> None:
    assert load_release_checker().validate_release("v0.2.0") == []
    dockerfile = (ROOT / "Dockerfile").read_text()
    for required in ("USER piphi", "HEALTHCHECK", 'VOLUME [\"/var/lib/piphi/octopus\"]', "--require-hashes", "io.piphi.manifest.sha256", "io.piphi.behaviors.sha256"):
        assert required in dockerfile


def test_exact_digest_verifier_accepts_complete_multiarch_attested_contract() -> None:
    module = load_verifier()
    digest = "sha256:" + "a" * 64
    inspection = f"Digest: {digest}\n Platform: linux/amd64\n Platform: linux/arm64\nattestation-manifest\nattestation-manifest\n"
    config = {
        "User": "piphi",
        "Volumes": {"/var/lib/piphi/octopus": {}},
        "Healthcheck": {"Test": ["CMD", "true"]},
        "Labels": {"org.opencontainers.image.version": "0.2.0", "org.opencontainers.image.revision": "abc", "io.piphi.manifest.sha256": "m", "io.piphi.behaviors.sha256": "b"},
    }
    module.validate_published_image(inspection, {platform: {"config": config} for platform in ("linux/amd64", "linux/arm64")}, digest=digest, version="0.2.0", revision="abc", manifest_sha256="m", behaviors_sha256="b")


def test_exact_digest_verifier_rejects_missing_architecture_or_attestation() -> None:
    module = load_verifier()
    digest = "sha256:" + "a" * 64
    with pytest.raises(AssertionError, match="platforms"):
        module.validate_published_image(f"Digest: {digest}\n Platform: linux/amd64\nattestation-manifest\nattestation-manifest\n", {}, digest=digest, version="0.2.0", revision="abc", manifest_sha256="m", behaviors_sha256="b")
    with pytest.raises(AssertionError, match="attestation"):
        module.validate_published_image(f"Digest: {digest}\n Platform: linux/amd64\n Platform: linux/arm64\n", {}, digest=digest, version="0.2.0", revision="abc", manifest_sha256="m", behaviors_sha256="b")


def test_central_release_workflow_has_octopus_candidate_and_immutable_qualification() -> None:
    workflow = (ROOT.parents[2] / ".github/workflows/release-app.yml").read_text()
    assert "Build and qualify Octopus Energy release candidate" in workflow
    assert "Qualify immutable published Octopus Energy image" in workflow
    assert "Verify exact published Octopus Energy digest" in workflow
    assert "provenance: mode=max" in workflow
    assert "sbom: true" in workflow
