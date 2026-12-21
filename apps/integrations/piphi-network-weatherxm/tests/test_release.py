from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[2]


def test_release_updates_every_version_projection(tmp_path: Path) -> None:
    for relative_path in (
        "pyproject.toml",
        "src/manifest.json",
        "src/piphi_network_weatherxm/settings.py",
        "experiences/weather/package.source.json",
    ):
        source = ROOT / relative_path
        destination = tmp_path / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)

    completed = subprocess.run(
        [sys.executable, str(ROOT / "scripts/release.py"), "--repo-root", str(tmp_path), "--set-version", "9.8.7", "--docker-image", "piphinetwork/weatherxm"],
        check=True,
        capture_output=True,
        text=True,
    )
    manifest = json.loads((tmp_path / "src/manifest.json").read_text())
    experience = json.loads((tmp_path / "experiences/weather/package.source.json").read_text())
    assert completed.stdout.strip() == "9.8.7"
    assert 'version = "9.8.7"' in (tmp_path / "pyproject.toml").read_text()
    assert 'INTEGRATION_VERSION = "9.8.7"' in (tmp_path / "src/piphi_network_weatherxm/settings.py").read_text()
    assert manifest["version"] == "9.8.7"
    assert manifest["image"] == "piphinetwork/weatherxm:9.8.7"
    assert manifest["runtime"]["linux"]["container"]["image"] == manifest["image"]
    assert experience["identity"]["version"] == "9.8.7"


def test_release_pipeline_enforces_supply_chain_gates() -> None:
    jobs = yaml.safe_load((REPO / ".github/workflows/release-app.yml").read_text(encoding="utf-8"))["jobs"]
    plan = next(step for step in jobs["plan"]["steps"] if step.get("id") == "plan")
    assert shlex.split(plan["run"]) == [
        "python", "scripts/release_plan.py", "--package", "${{ inputs.package_id }}",
        "--version", "${{ inputs.version }}",
    ]
    assert jobs["qualify"]["needs"] == "plan"
    assert jobs["qualify"]["uses"] == "./.github/workflows/reusable-app-ci.yml"
    publish = jobs["publish-oci"]
    assert set(publish["needs"]) == {"plan", "qualify"}
    steps = publish["steps"]
    by_id = {step["id"]: step for step in steps if "id" in step}
    contracts = by_id["contracts"]
    assert contracts["working-directory"] == "${{ needs.plan.outputs.app_path }}"
    assert "sha256sum '${{ needs.plan.outputs.manifest }}'" in contracts["run"]
    assert "sha256sum src/behaviors.json" in contracts["run"]
    build = by_id["build"]
    assert build["uses"].startswith("docker/build-push-action@")
    assert build["with"]["provenance"] == "mode=max"
    assert build["with"]["sbom"] is True
    assert build["with"]["push"] == "${{ inputs.publish }}"
    assert "MANIFEST_SHA256=${{ steps.contracts.outputs.manifest_sha256 }}" in build["with"]["build-args"]
    assert "BEHAVIORS_SHA256=${{ steps.contracts.outputs.behaviors_sha256 }}" in build["with"]["build-args"]

    # SHA256SUMS is for archives. OCI releases attest and publish the immutable image digest.
    assert by_id["artifact"]["env"]["BUILT_DIGEST"] == "${{ steps.build.outputs.digest }}"
    digest = "${{ steps.artifact.outputs.digest }}"
    attest = next(step for step in steps if "subject-digest" in step.get("with", {}))
    assert attest["uses"].startswith("actions/attest-build-provenance@")
    assert attest["with"]["subject-digest"] == digest
    assert attest["with"]["push-to-registry"] is True
    proposal = next(step for step in steps if "scripts/registry_proposal.py" in step.get("run", ""))
    assert shlex.split(proposal["run"]) == [
        "python", "scripts/registry_proposal.py", "--package", "${{ needs.plan.outputs.package_id }}",
        "--version", "${{ needs.plan.outputs.version }}", "--digest", digest,
    ]
    release = next(step for step in steps if step.get("uses", "").startswith("softprops/action-gh-release@"))
    assert release["if"] == "inputs.publish"
    assert {"release-evidence.json", "registry-proposal.json"} <= set(release["with"]["files"].splitlines())
    assert steps.index(contracts) < steps.index(build) < steps.index(by_id["artifact"])
    assert steps.index(by_id["artifact"]) < steps.index(attest) < steps.index(proposal) < steps.index(release)


def test_weatherxm_release_plan_and_oci_digest_gate(tmp_path: Path) -> None:
    # Isolate package discovery from unrelated apps without bypassing the actual CLI validators.
    app = tmp_path / ROOT.relative_to(REPO)
    scripts = ("release_plan.py", "registry_proposal.py", "app_tooling.py", "deployment_options.py")
    sources = [REPO / "scripts" / name for name in scripts]
    for source in [*sources, ROOT / "piphi-app.json", ROOT / "src/manifest.json", ROOT / "Dockerfile"]:
        target = tmp_path / source.relative_to(REPO)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)

    metadata_path = app / "piphi-app.json"
    manifest_path = app / "src/manifest.json"
    metadata = json.loads(metadata_path.read_text())
    manifest = json.loads(manifest_path.read_text())
    version = manifest["version"]
    package = "piphi-network-weatherxm"

    def run(script: str, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, f"scripts/{script}.py", "--package", package, "--version", version, *args],
            cwd=tmp_path, capture_output=True, text=True, env={**os.environ, "GITHUB_OUTPUT": ""},
        )

    blocked = run("release_plan")
    assert blocked.returncode != 0
    assert f"{package} remains legacy-static" in blocked.stderr

    # Simulate qualification only in the fixture. Full CI also requires the exact release image.
    metadata["ci"]["enforcement"] = "full"
    metadata_path.write_text(json.dumps(metadata))
    mismatch = run("release_plan")
    assert mismatch.returncode != 0
    assert "must match the release target" in mismatch.stderr
    image = f"ghcr.io/piphi-io/weatherxm:{version}"
    manifest["image"] = manifest["runtime"]["linux"]["container"]["image"] = image
    manifest["version"] = "0.0.0-invalid"
    manifest_path.write_text(json.dumps(manifest))
    drift = run("release_plan")
    assert drift.returncode != 0
    assert "package version does not match manifest version" in drift.stderr
    manifest["version"] = version
    manifest_path.write_text(json.dumps(manifest))
    planned = run("release_plan")
    assert planned.returncode == 0, planned.stderr
    plan = json.loads(planned.stdout)
    assert plan["artifact_kind"] == "oci"
    assert plan["publishing_mode"] == "piphi_managed"
    assert plan["tags"] == image
    assert plan["manifest"] == "src/manifest.json"

    output = tmp_path / "registry-proposal.json"
    rejected = run("registry_proposal", "--digest", "sha256:abcd")
    assert rejected.returncode != 0 and "--digest must be sha256:" in rejected.stderr
    assert not output.exists()
    digest = "sha256:" + "ab" * 32
    accepted = run("registry_proposal", "--digest", digest)
    assert accepted.returncode == 0, accepted.stderr
    proposal = json.loads(output.read_text())
    assert proposal["digest"] == digest
    assert proposal["image"] == image
    assert proposal["ref"] == f"apps/{package}/v{version}"
