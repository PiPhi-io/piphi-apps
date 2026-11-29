from __future__ import annotations

import importlib.util
import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_release_health_probe_handles_startup_failures(monkeypatch) -> None:
    spec = importlib.util.spec_from_file_location("qualifier", ROOT / "scripts/qualify_release_image.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr("urllib.request.urlopen", lambda *_args, **_kwargs: (_ for _ in ()).throw(ConnectionResetError()))
    assert module.http_status("http://127.0.0.1:1/health") == 0


def test_exact_release_metadata_preserves_governance() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    with (ROOT / "pyproject.toml").open("rb") as handle:
        project = tomllib.load(handle)["project"]
    version = "0.2.0"
    image = f"ghcr.io/piphi-io/piphi-network-waste-collection:{version}"
    assert manifest["version"] == project["version"] == version
    assert manifest["image"] == manifest["runtime"]["linux"]["container"]["image"] == image
    assert manifest["marketplace"]["quality_tier"] == "unrated"
    assert manifest["marketplace"]["governance"] == {
        "schema_version": 1,
        "publication_status": "draft",
        "rollout_percent": 0,
        "lifecycle_status": "active",
        "qualification": {"status": "unverified"},
    }


def test_container_and_release_enforce_exact_digest_contract() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    workflow = (ROOT / ".github/workflows/release.yml").read_text()
    qualifier = (ROOT / "scripts/qualify_release_image.py").read_text()
    assert re.search(r"^USER (?!0|root)\S+", dockerfile, re.MULTILINE)
    assert "HEALTHCHECK" in dockerfile
    for requirement in ("linux/amd64,linux/arm64", "provenance: mode=max", "sbom: true", "actions/attest@v4", "steps.build.outputs.digest"):
        assert requirement in workflow
    for requirement in ("@sha256:", "--read-only", "Healthcheck", "SBOM", "provenance", "401"):
        assert requirement in qualifier


def test_manual_scope_does_not_advertise_provider_features() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    text = json.dumps(manifest).casefold()
    assert set(manifest["commands"]) == {"refresh"}
    for unsupported in ("municipality lookup", "calendar import", "provider sync", "scraping"):
        assert unsupported not in text
