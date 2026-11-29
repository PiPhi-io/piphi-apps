from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from scripts.check_release import validate_release

ROOT = Path(__file__).parents[1]


def test_exact_release_contract() -> None:
    assert validate_release("v0.2.0") == []
    dockerfile = (ROOT / "Dockerfile").read_text()
    for required in ("USER piphi", "HEALTHCHECK", 'VOLUME ["/var/lib/piphi/aqara"]', "--require-hashes", "io.piphi.manifest.sha256", "io.piphi.behaviors.sha256"):
        assert required in dockerfile


def test_exact_digest_verifier_accepts_complete_contract() -> None:
    spec = importlib.util.spec_from_file_location("verify", ROOT / "scripts/verify_published_image.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    digest = "sha256:" + "a" * 64
    inspection = f"Digest: {digest}\n Platform: linux/amd64\n Platform: linux/arm64\nattestation-manifest\nattestation-manifest\n"
    config = {"User": "piphi", "Volumes": {"/var/lib/piphi/aqara": {}}, "Healthcheck": {"Test": ["CMD", "true"]}, "Labels": {"org.opencontainers.image.version": "0.2.0", "org.opencontainers.image.revision": "abc", "io.piphi.manifest.sha256": "m", "io.piphi.behaviors.sha256": "b"}}
    module.validate_published_image(inspection, {platform: {"config": config} for platform in ("linux/amd64", "linux/arm64")}, digest=digest, version="0.2.0", revision="abc", manifest_sha256="m", behaviors_sha256="b")


def test_exact_digest_verifier_rejects_missing_architecture() -> None:
    spec = importlib.util.spec_from_file_location("verify_missing", ROOT / "scripts/verify_published_image.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    digest = "sha256:" + "a" * 64
    with pytest.raises(AssertionError, match="platforms"):
        module.validate_published_image(f"Digest: {digest}\n Platform: linux/amd64\nattestation-manifest\nattestation-manifest\n", {}, digest=digest, version="0.2.0", revision="abc", manifest_sha256="m", behaviors_sha256="b")
