from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_exact_digest_verifier_accepts_complete_multi_arch_attested_contract() -> None:
    module = _load_script("verify_published_image")
    digest = "sha256:" + "a" * 64
    inspection = f"Digest: {digest}\n Platform: linux/amd64\n Platform: linux/arm64\nattestation-manifest\nattestation-manifest\n"
    config = {
        "User": "piphi", "Volumes": {"/var/lib/piphi": {}}, "Healthcheck": {"Test": ["CMD", "true"]},
        "Labels": {
            "org.opencontainers.image.version": "0.3.0", "org.opencontainers.image.revision": "abc",
            "io.piphi.manifest.sha256": "manifest", "io.piphi.behaviors.sha256": "behaviors",
        },
    }
    module.validate_published_image(
        inspection, {platform: {"config": config} for platform in ("linux/amd64", "linux/arm64")},
        digest=digest, version="0.3.0", revision="abc", manifest_sha256="manifest", behaviors_sha256="behaviors",
    )


def test_exact_digest_verifier_rejects_missing_architecture() -> None:
    module = _load_script("verify_published_image")
    digest = "sha256:" + "a" * 64
    with pytest.raises(AssertionError, match="platforms"):
        module.validate_published_image(
            f"Digest: {digest}\n Platform: linux/amd64\nattestation-manifest\nattestation-manifest\n",
            {}, digest=digest, version="0.3.0", revision="abc", manifest_sha256="m", behaviors_sha256="b",
        )
