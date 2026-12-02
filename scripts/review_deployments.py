"""Review all integration/service manifests without importing or executing apps.

Manifests are changed only through emitted patches, never by this tool.
Baseline and reports are generated artifacts; all other fields are protected.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from collections import Counter
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "docs/deployment-decisions.json"
BASELINE = ROOT / "docs/deployment-baseline.json"
CATEGORIES = {"native-preferred", "docker-preferred", "either", "hardware-dependent", "implementation-blocked"}
EXTRA_INPUTS = {
    "piphi-network-android-tv": ["src/piphi_network_android_tv/state.py", "tests/test_install_contract.py"],
    "piphi-network-bermuda-presence": ["src/piphi_network_bermuda_presence/schemas.py"],
    "piphi-network-modbus": ["src/piphi_network_modbus/state.py"],
    "piphi-network-dyson": ["src/piphi_network_dyson/state.py"],
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def semantic_sha(value):
    return sha(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def confined(relative):
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts or ":" in relative or "\\" in relative:
        raise ValueError("Unsafe review path")
    resolved = (ROOT / relative).resolve()
    if not resolved.is_relative_to(ROOT.resolve()):
        raise ValueError("Review path escapes repository")
    return resolved


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args])


def load_policy():
    policy = json.loads(POLICY.read_text(encoding="utf-8"))
    if policy.get("schema_version") != 1:
        raise ValueError("Unknown review version")
    for category, notes, requirements in policy["decisions"].values():
        if category not in CATEGORIES or not isinstance(notes, str) or not notes.strip():
            raise ValueError("Invalid package assessment")
        if not isinstance(requirements, list) or not all(isinstance(item, str) and item.strip() for item in requirements):
            raise ValueError("Invalid package prerequisites")
        if len(requirements) != len(set(requirements)):
            raise ValueError("Duplicate package prerequisites")
    return policy


def capture_baseline(policy):
    revision = policy["source_revision"]
    if len(revision) != 40 or any(char not in "0123456789abcdef" for char in revision):
        raise ValueError("Review must pin a full source commit")
    if git("rev-parse", revision).decode().strip() != revision:
        raise ValueError("Source revision mismatch")
    tracked = set(git("ls-tree", "-r", "--name-only", revision, "--", "apps").decode().splitlines())

    def blob(path):
        confined(path)
        return git("show", f"{revision}:{path}").decode("utf-8").replace("\r\n", "\n")

    packages = {}
    identities = set()
    for metadata_path in sorted(path for path in tracked if path.endswith("/piphi-app.json")):
        base = PurePosixPath(metadata_path).parent
        if str(base.parent) not in {"apps/integrations", "apps/services"}:
            continue
        metadata = json.loads(blob(metadata_path))
        for package in metadata["packages"]:
            if package["type"] not in {"integration", "platform_service"}:
                continue
            manifest_path = (base / package["manifest"]).as_posix()
            manifest = json.loads(blob(manifest_path))
            if base.name in packages or package["id"] in identities:
                raise ValueError("Duplicate reviewed package")
            if manifest.get("id") != package["id"]:
                raise ValueError("Package/manifest identity mismatch")
            identities.add(package["id"])
            inputs = {metadata_path, manifest_path}
            inputs.update(
                (base / name).as_posix() for name in [
                    "README.md", "Dockerfile", "pyproject.toml", "package.json", "go.mod",
                    *EXTRA_INPUTS.get(base.name, []),
                ] if (base / name).as_posix() in tracked
            )
            packages[base.name] = {
                "id": package["id"], "kind": package["type"], "version": package["version"],
                "manifest": manifest_path, "preserved_manifest_sha256": semantic_sha(manifest),
                "platforms": manifest.get("platforms", []),
                "runtime_types": {key: value.get("type") for key, value in manifest.get("runtime", {}).items()},
                "services": (manifest.get("requires") or {}).get("services", []),
                "existing_options": manifest.get("deployment_options"),
                "source_inputs": {path: sha(blob(path).encode()) for path in sorted(inputs)},
            }
    if packages.keys() != policy["decisions"].keys():
        raise ValueError("Review must cover exactly every integration and service")
    return {
        "schema_version": 1, "source_revision": revision,
        "scope": "Pinned packaging/source inputs, not a complete implementation or compatibility audit",
        "digest_format": "UTF-8/LF source text; canonical JSON for preserved manifest fields",
        "packages": packages,
    }


def proposed_fields(folder, record, policy):
    recommendation, notes, requirements = policy["decisions"][folder]
    legacy = any(platform in record["runtime_types"] for platform in ("windows", "macos"))
    if recommendation == "implementation-blocked":
        activation = "implementation-blocked"
    elif legacy:
        activation = "legacy-declarations-preserved"
    elif recommendation == "hardware-dependent":
        activation = "hardware-selection-required"
    else:
        activation = "candidate-options"
    review = {
        "schema_version": 1,
        "source_revision": policy["source_revision"],
        "recommendation": recommendation,
        "activation": activation,
        "windows_backends": [] if recommendation == "implementation-blocked" else ["native", "docker"],
        "requirements": requirements,
        "notes": notes,
        "evidence": "source-review-only",
    }
    fields = {"deployment_review": review}
    if record["existing_options"] is not None:
        fields["deployment_options"] = record["existing_options"]
    elif not legacy and recommendation != "implementation-blocked":
        if record["runtime_types"].get("linux") != "container" or "linux" not in record["platforms"]:
            raise ValueError("Cannot infer a Linux deployment declaration")
        platforms = {"linux": {"preferred_backend": "docker", "backends": {"docker": {"status": "supported"}}}}
        if activation == "candidate-options":
            platforms["windows"] = {
                "preferred_backend": "native" if recommendation == "native-preferred" else "docker",
                "backends": {
                    "native": {"status": "candidate", "requirements": sorted({"signed-native-artifact", "windows-runtime-qualification", *requirements})},
                    "docker": {"status": "candidate", "requirements": sorted({"docker-linux-engine", "host-container-routing", "windows-runtime-qualification", *requirements})},
                },
            }
        fields["deployment_options"] = {"schema_version": 1, "platforms": platforms}
    return fields


def verify_preserved(manifest, record):
    original = dict(manifest)
    original.pop("deployment_review", None)
    if record["existing_options"] is None:
        original.pop("deployment_options", None)
    if semantic_sha(original) != record["preserved_manifest_sha256"]:
        raise ValueError(f"Unreviewed non-deployment change: {record['manifest']}")


def reviewed_source_digests(policy, baseline):
    """Accept explicitly reviewed Dockerfile hash transitions, never manifest edits."""
    updates = policy.get("reviewed_source_updates", {})
    if not isinstance(updates, dict):
        raise TypeError("Invalid reviewed source updates")
    known = {
        path: digest for record in baseline["packages"].values()
        for path, digest in record["source_inputs"].items()
        if PurePosixPath(path).name == "Dockerfile"
    }
    accepted = {}
    for path, update in updates.items():
        if path not in known or not isinstance(update, dict) or set(update) != {
            "baseline_sha256", "reviewed_sha256", "reason", "evidence",
        }:
            raise ValueError("Source update must identify a pinned Dockerfile and exact review fields")
        reviewed = update["reviewed_sha256"]
        if (
            update["baseline_sha256"] != known[path]
            or not isinstance(reviewed, str) or len(reviewed) != 64
            or any(char not in "0123456789abcdef" for char in reviewed)
            or reviewed == known[path]
            or not isinstance(update["reason"], str) or not update["reason"].strip()
            or not isinstance(update["evidence"], str)
            or not update["evidence"].startswith("https://github.com/")
        ):
            raise ValueError("Source update needs matching old/new digests, reason and review evidence")
        accepted[path] = reviewed
    return accepted


def check(policy, baseline):
    if baseline["source_revision"] != policy["source_revision"]:
        raise ValueError("Stale review baseline")
    if baseline["packages"].keys() != policy["decisions"].keys():
        raise ValueError("Incomplete review decisions")
    current_folders = set()
    for metadata_path in sorted((ROOT / "apps").glob("*/*/piphi-app.json")):
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if any(item["type"] in {"integration", "platform_service"} for item in metadata["packages"]):
            current_folders.add(metadata_path.parent.name)
    if current_folders != baseline["packages"].keys():
        raise ValueError("Catalog coverage changed; review new or removed packages")
    reviewed = reviewed_source_digests(policy, baseline)
    rows = []
    for folder, record in sorted(baseline["packages"].items()):
        fields = proposed_fields(folder, record, policy)
        manifest = json.loads(confined(record["manifest"]).read_text(encoding="utf-8"))
        verify_preserved(manifest, record)
        for key in ("deployment_review", "deployment_options"):
            if manifest.get(key) != fields.get(key):
                raise ValueError(f"Stale or missing {key}: {folder}")
        for path, digest in record["source_inputs"].items():
            expected = reviewed.get(path, digest)
            if path != record["manifest"] and sha(confined(path).read_text(encoding="utf-8").encode()) != expected:
                raise ValueError(f"Review input changed: {path}")
        rows.append({
            "folder": folder, "id": record["id"], "kind": record["kind"],
            "version": record["version"], "manifest": record["manifest"],
            **fields["deployment_review"],
            "has_execution_options": "deployment_options" in fields,
            "existing_runtime_types": record["runtime_types"],
            "declared_services": record["services"],
        })
    return rows


def emit_patch(policy, baseline, batch, size):
    if not 1 <= size <= 20 or batch < 0:
        raise ValueError("Invalid patch batch")
    sections = []
    records = sorted(baseline["packages"].items())[batch * size:(batch + 1) * size]
    for folder, record in records:
        path = confined(record["manifest"])
        manifest = json.loads(path.read_text(encoding="utf-8"))
        verify_preserved(manifest, record)
        fields = proposed_fields(folder, record, policy)
        if manifest.get("deployment_review") == fields["deployment_review"]:
            if manifest.get("deployment_options") != fields.get("deployment_options"):
                raise ValueError("Do not ignore unfamiliar execution-option changes")
            continue
        if "deployment_review" in manifest:
            raise ValueError("Do not overwrite an unfamiliar review")
        if record["existing_options"] is not None:
            fields.pop("deployment_options", None)
        elif "deployment_options" in manifest:
            raise ValueError("Do not overwrite unfamiliar execution options")
        identity_line = f'  "id": {json.dumps(record["id"])},'
        if identity_line not in path.read_text(encoding="utf-8").splitlines():
            raise ValueError("Unexpected manifest formatting; inspect before editing")
        # Keep generated metadata to one root property per line; the report is
        # the expanded human-readable review, and unrelated formatting stays put.
        lines = [
            f"  {json.dumps(key)}: {json.dumps(value, ensure_ascii=False)},"
            for key, value in fields.items()
        ]
        sections.append(
            f"*** Update File: {path.as_posix()}\n@@\n {identity_line}\n"
            + "".join(f"+{line}\n" for line in lines)
        )
    return "*** Begin Patch\n" + "".join(sections) + "*** End Patch\n"


def write_reports(policy, baseline, rows):
    report = {
        "schema_version": 1, "source_revision": policy["source_revision"],
        "scope": policy["scope"], "packages_reviewed": len(rows),
        "recommendations": dict(sorted(Counter(row["recommendation"] for row in rows).items())),
        "activations": dict(sorted(Counter(row["activation"] for row in rows).items())),
        "policy_sha256": sha(POLICY.read_text(encoding="utf-8").encode()),
        "baseline_sha256": sha(BASELINE.read_text(encoding="utf-8").encode()),
        "reviewed_source_updates": policy.get("reviewed_source_updates", {}),
        "packages": rows,
    }
    (ROOT / "docs/deployment-review.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Integration and service deployment review", "",
        "**Source review, not Windows/device certification.** Candidate paths cannot execute.",
        "Existing platforms, runtimes, versions, artifacts and dependency edges are preserved.", "",
        f"Source baseline: `{policy['source_revision']}`. All {len(rows)} integration/service packages are covered.",
        "Widgets are outside this runtime review. See [rollout notes](deployment-catalog-review.md).", "",
        "| Package | Recommendation | Metadata action | Prerequisites and assessment |",
        "| --- | --- | --- | --- |",
    ]
    for row in rows:
        note = (row["notes"] + " Prerequisites: " + ", ".join(row["requirements"])).replace("|", "\\|")
        lines.append(f"| {row['id']} | {row['recommendation']} | {row['activation']} | {note} |")
    if policy.get("reviewed_source_updates"):
        lines += ["", "## Reviewed source updates", ""]
        for path, update in policy["reviewed_source_updates"].items():
            lines.append(f"- `{path}`: {update['reason']} [CI evidence]({update['evidence']}).")
            lines.append(f"  SHA-256 `{update['baseline_sha256']}` → `{update['reviewed_sha256']}`. Original baseline is retained.")
    lines += ["", "## Pinned source references", ""]
    for folder, record in sorted(baseline["packages"].items()):
        links = [
            f"[{path}](https://github.com/PiPhi-io/piphi-apps/blob/{policy['source_revision']}/{path})"
            for path in record["source_inputs"]
        ]
        lines.append(f"- **{record['id']}**: " + ", ".join(links))
    (ROOT / "docs/deployment-review.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {key: report[key] for key in ("packages_reviewed", "recommendations", "activations")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--capture-baseline", action="store_true")
    actions.add_argument("--emit-patch", action="store_true")
    actions.add_argument("--report", action="store_true")
    parser.add_argument("--batch", type=int, default=0)
    parser.add_argument("--batch-size", type=int, default=10)
    args = parser.parse_args()
    policy = load_policy()
    if args.capture_baseline:
        baseline = capture_baseline(policy)
        BASELINE.write_text(json.dumps(baseline, indent=2) + "\n", encoding="utf-8")
        print(f"Captured {len(baseline['packages'])} pinned package records")
        return
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    if args.emit_patch:
        print(emit_patch(policy, baseline, args.batch, args.batch_size), end="")
        return
    rows = check(policy, baseline)
    if args.report:
        print(json.dumps(write_reports(policy, baseline, rows), indent=2))
    else:
        print(f"Checked {len(rows)} reviewed manifests and preserved non-deployment fields")


if __name__ == "__main__":
    main()
