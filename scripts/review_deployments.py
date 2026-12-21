"""Review all integration/service manifests without importing or executing apps.

Manifests are changed only through emitted patches, never by this tool.
Baseline and reports are generated artifacts; all other fields are protected.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import subprocess
from collections import Counter
from pathlib import Path, PurePosixPath

import backend_preferences
from deployment_options import validate_deployment_options, validate_deployment_review

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "docs/deployment-decisions.json"
BASELINE = ROOT / "docs/deployment-baseline.json"
# UTF-8/LF digest recorded in deployment-review.json before explicit runtime kinds.
OMITTED_KIND_BASELINE_SHA256 = "dee0c450067f2be3f91e40dc2e467da5fbb0e942bf26b66b1212fbae717dcb04"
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


def proposed_fields(folder, record, policy, *, preferences=None):
    recommendation, notes, requirements = policy["decisions"][folder]
    legacy = any(platform in record["runtime_types"] for platform in ("windows", "macos"))
    if record.get("reviewed_source_revision"):
        activation = "reviewed-options"
    elif recommendation == "implementation-blocked":
        activation = "implementation-blocked"
    elif legacy:
        activation = "legacy-declarations-preserved"
    elif recommendation == "hardware-dependent":
        activation = "hardware-selection-required"
    else:
        activation = "candidate-options"
    review = {
        "schema_version": 1,
        "source_revision": record.get("reviewed_source_revision", policy["source_revision"]),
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
    if preferences is not False:
        if preferences is None:
            preferences = backend_preferences.load_policy()
        return backend_preferences.apply_preferences(folder, fields, preferences)
    return fields


def render_root_field(text, name, value):
    """Replace one generated root JSON value without reformatting app source."""
    matches = list(re.finditer(rf'^  "{re.escape(name)}":\s*', text, re.MULTILINE))
    if len(matches) != 1:
        raise ValueError(f"Expected one root {name} field")
    start = matches[0].end()
    _, length = json.JSONDecoder().raw_decode(text[start:])
    return text[:start] + json.dumps(value, ensure_ascii=False) + text[start + length:]


def refresh_preferences(policy, baseline):
    """Regenerate only reviewed metadata, accepting only known old/new inputs."""
    preferences = backend_preferences.load_policy(baseline["packages"].keys())
    pending = []
    for folder, record in sorted(baseline["packages"].items()):
        path = confined(record["manifest"])
        text = path.read_text(encoding="utf-8")
        manifest = json.loads(text)
        before = proposed_fields(folder, record, policy, preferences=False)
        after = proposed_fields(folder, record, policy, preferences=preferences)
        predecessor = backend_preferences.predecessor_fields(folder, before, preferences)
        provisional = backend_preferences.provisional_fields(folder, before)
        validate_deployment_review(after["deployment_review"])
        if "deployment_options" in after:
            validate_deployment_options(after["deployment_options"])
        for key in ("deployment_review", "deployment_options"):
            allowed = [before.get(key), after.get(key)]
            if predecessor is not None:
                allowed.append(predecessor.get(key))
            if provisional is not None:
                allowed.append(provisional.get(key))
            if manifest.get(key) not in allowed:
                raise ValueError(f"Do not overwrite unfamiliar {key}: {folder}")
        verify_preserved(manifest, record, expected_options=manifest.get("deployment_options"))
        backend_preferences.verify_preference_only_options(
            before.get("deployment_options"), after.get("deployment_options"),
        )
        updated = text
        for key in ("deployment_review", "deployment_options"):
            if manifest.get(key) != after.get(key):
                updated = render_root_field(updated, key, after[key])
        expected = {**manifest, **after}
        if json.loads(updated) != expected:
            raise ValueError("Generated correction changed unrelated manifest content")
        pending.append((path, text, updated))
    # Check every input before any writes. This is generation from explicit
    # reviewed policy, never a blanket JSON rewrite or guessed migration.
    if any(path.read_text(encoding="utf-8") != text for path, text, _ in pending):
        raise ValueError("Manifest changed during preference generation")
    for path, text, updated in pending:
        if text != updated:
            path.write_text(updated, encoding="utf-8", newline="\n")
    return len(pending)


def preference_source_evidence(baseline):
    """Hash pinned entrypoints/packaging inputs; never import application code."""
    preferences = backend_preferences.load_policy(baseline["packages"].keys())
    revision = preferences["source_revision"]
    tracked = set(git("ls-tree", "-r", "--name-only", revision, "--", "apps").decode().splitlines())
    evidence = {}
    extras = {
        "official-piphi-network-gps-integration": ["server.ts"],
        "piphi-network-atmotube": ["atmotube/client.go", "atmotube/spec.go"],
        "piphi-network-matter": ["src/main.ts"],
        "piphi-ble-gateway-sidecar": ["src/piphi_ble_gateway_sidecar/scanner.py", "src/piphi_ble_gateway_sidecar/bluez.py"],
        "piphi-matter-js-sidecar": ["src/index.ts"],
        "piphi-zwave-js-sidecar": ["src/index.ts"],
    }
    for folder, record in sorted(baseline["packages"].items()):
        package_revision = record.get("reviewed_source_revision", revision)
        base = PurePosixPath(record["manifest"]).parent
        if base.name == "src":
            base = base.parent
        tokens = {
            (base / name).as_posix() for name in (
                "piphi-app.json", "README.md", "Dockerfile", "dockerfile", "pyproject.toml",
                "package.json", "go.mod", "native-build.json", *extras.get(folder, []),
            )
        } & tracked
        profile_path = (base / "native-build.json").as_posix()
        if profile_path in tokens:
            profile = json.loads(git("show", f"{package_revision}:{profile_path}"))
            module = profile["entrypoint"].split(":")[0].replace(".", "/")
            entrypoint = (base / profile["source_directory"] / f"{module}.py").as_posix()
            if entrypoint not in tracked:
                raise ValueError(f"Missing pinned source entrypoint: {entrypoint}")
            tokens.add(entrypoint)
        hashes = {}
        for token in sorted(tokens):
            data = git("show", f"{package_revision}:{token}").decode("utf-8").replace("\r\n", "\n")
            if confined(token).read_text(encoding="utf-8") != data:
                raise ValueError(f"Preference evidence changed; re-review source: {token}")
            hashes[token] = sha(data.encode())
        evidence[folder] = hashes
    return evidence


def matches_omitted_kind_baseline(original, record):
    """Prove the exact historical record and every field except the new kind."""
    historical = dict(original)
    del historical["kind"]
    if semantic_sha(historical) != record["preserved_manifest_sha256"]:
        return False
    text = BASELINE.read_text(encoding="utf-8")
    if sha(text.encode()) != OMITTED_KIND_BASELINE_SHA256:
        return False
    return record in json.loads(text)["packages"].values()


def verify_preserved(manifest, record, *, expected_options=None):
    if record.get("kind") not in ("integration", "platform_service") or manifest.get("kind") != record["kind"]:
        raise ValueError(f"Missing or mismatched manifest kind: {record['manifest']}")
    original = dict(manifest)
    original.pop("deployment_review", None)
    if record["existing_options"] is None:
        original.pop("deployment_options", None)
    elif expected_options is not None:
        # Existing options remain protected except for a separately reviewed
        # preference within the same platform/backend set (currently 433 MHz).
        backend_preferences.verify_preference_only_options(record["existing_options"], expected_options)
        if original.get("deployment_options") != expected_options:
            raise ValueError("Unreviewed existing execution-option change")
        original["deployment_options"] = record["existing_options"]
    if (
        semantic_sha(original) != record["preserved_manifest_sha256"]
        and not matches_omitted_kind_baseline(original, record)
    ):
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


def reviewed_package_records(policy, baseline):
    """Explicit immutable package review; retain the original catalog baseline."""
    records = copy.deepcopy(baseline["packages"])
    updates = policy.get("reviewed_package_updates", {})
    if not isinstance(updates, dict):
        raise ValueError("Invalid package source reviews")
    for folder, update in updates.items():
        if folder not in records or not isinstance(update, dict) or set(update) != {
            "baseline_manifest_sha256", "source_revision", "reason",
        }:
            raise ValueError("Package review needs an existing package and exact review fields")
        original = records[folder]
        revision = update["source_revision"]
        if (
            update["baseline_manifest_sha256"] != original["preserved_manifest_sha256"]
            or not isinstance(revision, str) or not re.fullmatch("[a-f0-9]{40}", revision)
            or not isinstance(update["reason"], str) or not update["reason"].strip()
        ):
            raise ValueError("Package review needs its exact baseline, immutable revision and rationale")
        source = {
            path: git("show", f"{revision}:{path}").decode("utf-8").replace("\r\n", "\n")
            for path in original["source_inputs"]
        }
        manifest = json.loads(source[original["manifest"]])
        if manifest.get("id") != original["id"]:
            raise ValueError("Package review cannot replace a package identity")
        if manifest.get("kind") != original["kind"]:
            raise ValueError("Package review requires the pinned manifest kind")
        preserved = dict(manifest)
        preserved.pop("deployment_review", None)
        records[folder] = {
            **original, "version": manifest["version"],
            "platforms": manifest.get("platforms", []),
            "runtime_types": {key: value.get("type") for key, value in manifest.get("runtime", {}).items()},
            "services": (manifest.get("requires") or {}).get("services", []),
            "existing_options": manifest.get("deployment_options"),
            "preserved_manifest_sha256": semantic_sha(preserved),
            "source_inputs": {path: sha(text.encode()) for path, text in source.items()},
            "reviewed_source_revision": revision,
        }
    return records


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
    preferences = backend_preferences.load_policy(baseline["packages"].keys())
    rows = []
    for folder, record in sorted(reviewed_package_records(policy, baseline).items()):
        fields = proposed_fields(folder, record, policy, preferences=preferences)
        validate_deployment_review(fields["deployment_review"])
        if "deployment_options" in fields:
            validate_deployment_options(fields["deployment_options"])
        manifest = json.loads(confined(record["manifest"]).read_text(encoding="utf-8"))
        verify_preserved(manifest, record, expected_options=fields.get("deployment_options"))
        for key in ("deployment_review", "deployment_options"):
            if manifest.get(key) != fields.get(key):
                raise ValueError(f"Stale or missing {key}: {folder}")
        for path, digest in record["source_inputs"].items():
            expected = digest if record.get("reviewed_source_revision") else reviewed.get(path, digest)
            if path != record["manifest"] and sha(confined(path).read_text(encoding="utf-8").encode()) != expected:
                raise ValueError(f"Review input changed: {path}")
        rows.append({
            "folder": folder, "id": record["id"], "kind": record["kind"],
            "version": record["version"], "manifest": record["manifest"],
            **fields["deployment_review"],
            "has_execution_options": "deployment_options" in fields,
            "existing_runtime_types": record["runtime_types"],
            "declared_services": record["services"],
            "execution_preferences": {
                p: value["preferred_backend"]
                for p, value in fields.get("deployment_options", {}).get("platforms", {}).items()
            },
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
    evidence_baseline = {**baseline, "packages": reviewed_package_records(policy, baseline)}
    report = {
        "schema_version": 1, "source_revision": policy["source_revision"],
        "scope": policy["scope"], "packages_reviewed": len(rows),
        "recommendations": dict(sorted(Counter(row["recommendation"] for row in rows).items())),
        "activations": dict(sorted(Counter(row["activation"] for row in rows).items())),
        "policy_sha256": sha(POLICY.read_text(encoding="utf-8").encode()),
        "baseline_sha256": sha(BASELINE.read_text(encoding="utf-8").encode()),
        "reviewed_source_updates": policy.get("reviewed_source_updates", {}),
        "reviewed_package_updates": policy.get("reviewed_package_updates", {}),
        "preference_policy_sha256": sha(backend_preferences.POLICY.read_bytes()),
        "preference_source_revision": backend_preferences.load_policy()["source_revision"],
        "preference_source_evidence": preference_source_evidence(evidence_baseline),
        "upstream_research_sha256": sha((ROOT / "docs/backend-research.json").read_bytes()),
        "packages": rows,
    }
    (ROOT / "docs/deployment-review.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Integration and service deployment review", "",
        "**Source review, not Windows/device certification.** Unreviewed candidate paths cannot execute.",
        "The original catalog baseline is preserved; explicit package transitions pin separate immutable source commits.", "",
        f"Source baseline: `{policy['source_revision']}`. All {len(rows)} integration/service packages are covered.",
        f"Per-OS preference review: `{report['preference_source_revision']}`; packaging and entrypoint SHA-256 inputs are in the JSON report.",
        "Widgets are outside this runtime review. See [rollout notes](deployment-catalog-review.md).", "",
        "See [upstream research and limits](backend-research.md) and its [citation ledger](backend-research.json).",
        "OS preferences below are evidence-informed architectural choices, not execution grants.",
        "Every package has an architectural target, including unfinished implementations.",
        "Implementation status and remaining work stay separate from execution eligibility.",
        "Existing Linux OCI execution remains unchanged even where native hardware ownership is the architectural target.",
        "Undeclared target backends remain advisory; no execution backend is synthesized.", "",
        "| Package | Linux | Windows | macOS | Current execution gate | Architecture rationale |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        note = (row["preference_reason"] + " Prerequisites: " + ", ".join(row["requirements"])).replace("|", "\\|")
        choices = " | ".join(row["platform_preferences"][p] or "unreviewed" for p in backend_preferences.PLATFORMS)
        lines.append(f"| {row['id']} | {choices} | {row['activation']} | {note} |")
    lines += ["", "## Architectural targets not yet declared for execution", "",
              "These retain the existing operational preference; implementing the target requires a separate reviewed backend declaration.", ""]
    for row in rows:
        for platform, current in row["execution_preferences"].items():
            desired = row["platform_preferences"][platform]
            if desired != current:
                lines.append(f"- **{row['folder']} / {platform}**: architectural `{desired}`, existing operational `{current}`.")
    lines += ["", "## Cross-platform implementation plans", "",
              "These plans recommend a direction; they do not enable a backend or remove quarantine.", ""]
    for row in rows:
        if not row.get("platform_plans"):
            continue
        lines += [f"### {row['id']}", ""]
        for platform, plan in row["platform_plans"].items():
            lines += [f"- **{platform} / {row['platform_preferences'][platform]}** — `{plan['implementation_status']}`: {plan['approach']}"]
            lines.extend(f"  - {item}" for item in plan["remaining_work"])
        lines.append("")
    if policy.get("reviewed_source_updates"):
        lines += ["", "## Reviewed source updates", ""]
        for path, update in policy["reviewed_source_updates"].items():
            lines.append(f"- `{path}`: {update['reason']} [CI evidence]({update['evidence']}).")
            lines.append(f"  SHA-256 `{update['baseline_sha256']}` → `{update['reviewed_sha256']}`. Original baseline is retained.")
    lines += ["", "## Pinned source references", ""]
    for folder, record in sorted(evidence_baseline["packages"].items()):
        reference_revision = record.get("reviewed_source_revision", policy["source_revision"])
        links = [
            f"[{path}](https://github.com/PiPhi-io/piphi-apps/blob/{reference_revision}/{path})"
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
    actions.add_argument("--refresh-preferences", action="store_true",
                         help="Regenerate only explicit per-OS preferences; preserve eligibility and runtime paths")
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
    if args.refresh_preferences:
        print(f"Refreshed {refresh_preferences(policy, baseline)} package preferences")
        return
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
