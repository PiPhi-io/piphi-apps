from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_release_updates_every_version_projection(tmp_path: Path) -> None:
    for relative_path in (
        "pyproject.toml",
        "src/manifest.json",
        "src/piphi_network_tuya/settings.py",
        "experiences/devices/package.source.json",
        "piphi-app.json",
        "native-build.json",
    ):
        source = ROOT / relative_path
        destination = tmp_path / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)

    copied_script = tmp_path / "scripts" / "release.py"
    copied_script.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "scripts/release.py", copied_script)
    completed = subprocess.run(
        [sys.executable, str(copied_script), "--set-version", "9.8.7"],
        check=True,
        capture_output=True,
        text=True,
    )

    manifest = json.loads((tmp_path / "src/manifest.json").read_text())
    experience = json.loads(
        (tmp_path / "experiences/devices/package.source.json").read_text()
    )
    assert completed.stdout.strip() == "9.8.7"
    assert 'version = "9.8.7"' in (tmp_path / "pyproject.toml").read_text()
    assert 'INTEGRATION_VERSION = "9.8.7"' in (
        tmp_path / "src/piphi_network_tuya/settings.py"
    ).read_text()
    assert manifest["version"] == "9.8.7"
    assert manifest["image"].endswith(":9.8.7")
    assert manifest["image"].startswith("ghcr.io/piphi-io/")
    assert manifest["runtime"]["linux"]["container"]["image"] == manifest["image"]
    original = json.loads((ROOT / "src/manifest.json").read_text(encoding="utf-8"))
    original["version"] = "9.8.7"
    original["image"] = original["runtime"]["linux"]["container"]["image"] = manifest["image"]
    assert manifest == original
    assert experience["identity"]["version"] == "9.8.7"
    app = json.loads((tmp_path / "piphi-app.json").read_text())
    assert app["packages"][0]["version"] == "9.8.7"
    native = json.loads((ROOT / "native-build.json").read_bytes())
    assert json.loads((tmp_path / "native-build.json").read_bytes()) == {
        **native, "package_version": "9.8.7"
    }


def test_release_pipeline_enforces_supply_chain_gates() -> None:
    release = (ROOT.parents[2] / ".github/workflows/release-app.yml").read_text()

    assert "Ensure release tag does not exist" in release
    assert "provenance: mode=max" in release
    assert "sbom: true" in release
    assert "Attest published image" in release
    assert "Create namespaced GitHub release" in release
    assert "Build and qualify Tuya release candidate" in release
    assert "Qualify immutable published Tuya image" in release


def test_container_uses_locked_dependencies() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    requirements = (ROOT / "requirements.lock").read_text()
    assert "--requirement requirements.lock" in dockerfile
    assert "--no-deps ." in dockerfile
    assert "tinytuya==1.20.0" in requirements
