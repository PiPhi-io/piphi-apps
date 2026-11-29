from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _config() -> dict[str, object]:
    return {
        "User": "piphi",
        "Volumes": {"/var/lib/piphi/bermuda-presence": {}},
        "Healthcheck": {"Test": ["CMD", "true"]},
        "Labels": {
            "org.opencontainers.image.version": "0.2.3",
            "org.opencontainers.image.revision": "a" * 40,
            "io.piphi.manifest.sha256": "b" * 64,
            "io.piphi.behaviors.sha256": "c" * 64,
        },
    }


def test_release_candidate_metadata_contract(monkeypatch) -> None:
    module = _load("qualify_release_image")
    monkeypatch.setattr(module, "run", lambda *_args, **_kwargs: type("Result", (), {"stdout": json.dumps([{"Config": _config()}])})())
    module.validate_image_metadata(
        "bermuda:test", version="0.2.3", revision="a" * 40,
        manifest_sha256="b" * 64, behaviors_sha256="c" * 64,
    )


def test_exact_published_digest_contract_rejects_missing_attestations() -> None:
    module = _load("verify_published_image")
    inspection = "Digest: sha256:" + "d" * 64 + "\n Platform: linux/amd64\n Platform: linux/arm64\n"
    images = {platform: {"config": _config()} for platform in module.REQUIRED_PLATFORMS}
    with pytest.raises(AssertionError, match="attestations"):
        module.validate_published_image(
            inspection, images, digest="sha256:" + "d" * 64, version="0.2.3",
            revision="a" * 40, manifest_sha256="b" * 64, behaviors_sha256="c" * 64,
        )
