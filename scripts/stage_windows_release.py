"""Stage a Windows signing input without issuing a release artifact set."""

from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path

from verify_native_build_results import confined, digest, verify_pe


def stage(app: Path, config_path: Path, source_revision: str, output: Path) -> None:
    if not re.fullmatch(r"[a-f0-9]{40}", source_revision):
        raise ValueError("Source revision must be a full Git commit SHA")

    config = json.loads(config_path.read_text(encoding="utf-8"))
    if (
        config.get("contract") != "piphi.native-bundle-authoring.v1"
        or config.get("target") != {"platform": "windows", "architecture": "amd64"}
        or config.get("signing", {}).get("kind") != "authenticode"
    ):
        raise ValueError("Expected a Windows amd64 Authenticode bundle configuration")

    package_id = config["package_id"]
    version = config["package_version"]
    metadata = json.loads((app / "piphi-app.json").read_text(encoding="utf-8"))
    packages = [package for package in metadata["packages"] if package["id"] == package_id]
    if len(packages) != 1 or packages[0]["version"] != version:
        raise ValueError("Bundle package ID or version does not match piphi-app.json")
    manifest_path = confined(app, packages[0]["manifest"])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (manifest.get("id"), manifest.get("version")) != (package_id, version):
        raise ValueError("Bundle manifest ID or version does not match")

    binary = confined(app, config["binary"])
    if binary.suffix.lower() != ".exe":
        raise ValueError("Bundle binary must be an .exe")
    verify_pe(binary)
    output.mkdir()
    staged_binary = output / binary.name
    shutil.copyfile(binary, staged_binary)

    receipt = {
        "status": "pending_authenticode_signing",
        "package_id": package_id,
        "package_version": version,
        "source_revision": source_revision,
        "target": config["target"],
        "bundle_config_sha256": digest(config_path),
        "manifest_sha256": digest(manifest_path),
        "binary": {
            "path": staged_binary.name,
            "size_bytes": staged_binary.stat().st_size,
            "sha256": digest(staged_binary),
        },
    }
    (output / "signing-input.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        stage(args.app, args.config, args.source_revision, args.output)
    except (KeyError, OSError, ValueError) as error:
        parser.exit(1, f"Windows release staging failed: {error}\n")


if __name__ == "__main__":
    main()
