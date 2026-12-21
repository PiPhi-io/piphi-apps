"""Report candidate deployment drift without modifying the review."""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import review_deployments as review

MISSING = object()
GENERATED = {"deployment_review", "deployment_options"}


def change(path, before, after):
    return {"path": path, "before_sha256": before, "after_sha256": after}


def pointers(before, after, path=""):
    """RFC 6901 paths; hash added/deleted subtrees as units. Null is not absence."""
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(before.keys() | after.keys()):
            token = key.replace("~", "~0").replace("/", "~1")
            yield from pointers(before.get(key, MISSING), after.get(key, MISSING), f"{path}/{token}")
    elif isinstance(before, list) and isinstance(after, list):
        for index in range(max(len(before), len(after))):
            yield from pointers(before[index] if index < len(before) else MISSING,
                                after[index] if index < len(after) else MISSING, f"{path}/{index}")
    else:
        old = None if before is MISSING else review.semantic_sha(before)
        new = None if after is MISSING else review.semantic_sha(after)
        if old != new:
            yield change(path, old, new)


def eligibility_changed(fields, current, diffs):
    if any(item["path"].split("/")[1:3] in [
        ["deployment_review"], ["deployment_review", "activation"],
        ["deployment_review", "requirements"], ["deployment_review", "windows_backends"],
    ] for item in diffs):
        return True
    options = [item["path"] for item in diffs if item["path"].startswith("/deployment_options")]
    if any(not re.fullmatch(r"/deployment_options/platforms/[^/]+/preferred_backend", p) for p in options):
        return True
    try:
        review.backend_preferences.verify_preference_only_options(
            fields.get("deployment_options"), current.get("deployment_options"))
    except (ValueError, TypeError, AttributeError, KeyError):
        return True
    return False


def lf_sha(data):
    return review.sha(data.decode("utf-8").replace("\r\n", "\n").encode())


def compare_package(record, original, fields, current, preferences, updates, read):
    preserved = dict(original)
    preserved.pop("deployment_review", None)
    if review.semantic_sha(preserved) != record["preserved_manifest_sha256"]:
        raise ValueError("Historical manifest mismatch")
    if preserved.setdefault("kind", record["kind"]) != record["kind"]:
        raise ValueError("Historical kind mismatch")
    preserved.pop("deployment_options", None)
    manifest = list(pointers(preserved, {k: v for k, v in current.items() if k not in GENERATED}))
    deployment = list(pointers(fields, {k: v for k, v in current.items() if k in GENERATED}))

    expected = dict(preferences)
    for path, digest in record["source_inputs"].items():
        if path == record["manifest"]:
            continue
        if not record.get("reviewed_source_revision"):
            digest = updates.get(path, digest)
        if expected.setdefault(path, digest) != digest:
            raise ValueError("Inconsistent source evidence")
    sources = []
    for path, digest in sorted(expected.items()):
        if not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Invalid source digest")
        data = read(path)
        actual = None if data is None else lf_sha(data)
        if actual != digest:
            sources.append(change(path, digest, actual))
    return {
        "manifest": record["manifest"], "manifest_diffs": manifest, "deployment_diffs": deployment,
        "eligibility_drift": eligibility_changed(fields, current, deployment),
        "sources_checked": len(expected), "source_diffs": sources,
        "unreviewed": bool(manifest or deployment or sources),
    }


def read_source(path):
    try:
        return review.confined(path).read_bytes()
    except FileNotFoundError:
        return None


def unique_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate JSON field")
    return result


def build_report():
    policy = review.load_policy()
    baseline = json.loads(review.BASELINE.read_text(encoding="utf-8"))
    folders = baseline["packages"].keys()
    prefs = review.backend_preferences.load_policy(folders)
    # Use the committed evidence inventory, never a candidate's edited hash list.
    ledger = review.git("show", "HEAD:docs/deployment-review.json")
    history = json.loads(ledger)
    evidence = history["preference_source_evidence"]
    if (history["baseline_sha256"] != review.OMITTED_KIND_BASELINE_SHA256
            or lf_sha(review.BASELINE.read_bytes()) != history["baseline_sha256"]
            or lf_sha(review.POLICY.read_bytes()) != history["policy_sha256"]
            or lf_sha(review.backend_preferences.POLICY.read_bytes()) != history["preference_policy_sha256"]
            or history["preference_source_revision"] != prefs["source_revision"]
            or not history["source_revision"] == policy["source_revision"] == baseline["source_revision"]
            or folders != policy["decisions"].keys() or folders != evidence.keys()):
        raise ValueError("Inconsistent history")
    updates = review.reviewed_source_digests(policy, baseline)
    records = review.reviewed_package_records(policy, baseline)
    rows = {}
    for folder, record in sorted(records.items()):
        revision = record.get("reviewed_source_revision", policy["source_revision"])
        path = record["manifest"]
        original = json.loads(review.git("show", f"{revision}:{path}"))
        fields = review.proposed_fields(folder, record, policy, preferences=prefs)
        data = read_source(path)
        current = {} if data is None else json.loads(data.decode("utf-8"), object_pairs_hook=unique_object)
        rows[folder] = {
            "source_revision": revision,
            "preference_revision": record.get("reviewed_source_revision", prefs["source_revision"]),
            **compare_package(record, original, fields, current, evidence[folder], updates, read_source),
        }
    catalog = set()
    for path in (review.ROOT / "apps").glob("*/*/piphi-app.json"):
        metadata = json.loads(review.confined(path.relative_to(review.ROOT).as_posix()).read_text(encoding="utf-8"))
        if any(p["type"] in {"integration", "platform_service"} for p in metadata["packages"]):
            catalog.add(path.parent.name)
    coverage = sorted(catalog ^ folders)
    ledger_changed = lf_sha(read_source("docs/deployment-review.json") or b"") != lf_sha(ledger)
    return {
        "schema_version": 1, "packages": rows, "catalog_drift": coverage, "ledger_changed": ledger_changed,
        "manifest_packages_beyond_kind": sum(any(d["path"] != "/kind" for d in row["manifest_diffs"])
                                             for row in rows.values()),
        "distinct_source_paths_changed": len({d["path"] for row in rows.values() for d in row["source_diffs"]}),
        "eligibility_packages_changed": sum(row["eligibility_drift"] for row in rows.values()),
        "unreviewed": bool(coverage or ledger_changed or any(row["unreviewed"] for row in rows.values())),
    }


def write_report(report):
    root = Path(os.environ["TEMP"]).resolve(strict=True)
    directory = root / "opencode"
    directory.mkdir(exist_ok=True)
    if directory.resolve(strict=True) != directory:
        raise ValueError("Redirected report directory")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", delete=False,
                                     dir=directory, prefix="deployment-drift-", suffix=".json") as output:
        json.dump(report, output, sort_keys=True, indent=2, allow_nan=False)
        output.write("\n")
        return output.name


def main():
    try:
        report = build_report()
        print(write_report(report))
        return int(report["unreviewed"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.CalledProcessError):
        print("Cannot complete deployment drift comparison; check history and input files.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    sys.exit(main())
