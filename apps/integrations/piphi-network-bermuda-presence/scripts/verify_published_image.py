#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import subprocess
from typing import Any

REQUIRED_PLATFORMS = {"linux/amd64", "linux/arm64"}
STATE_VOLUME = "/var/lib/piphi/bermuda-presence"


def validate_published_image(
    inspection: str,
    images: dict[str, Any],
    *,
    digest: str,
    version: str,
    revision: str,
    manifest_sha256: str,
    behaviors_sha256: str,
) -> None:
    match = re.search(r"(?m)^Digest:\s+(sha256:[0-9a-f]{64})\s*$", inspection)
    if match is None or match.group(1) != digest:
        raise AssertionError("published index does not match the exact qualified digest")
    platforms = set(re.findall(r"(?m)^\s*Platform:\s+([^\s]+)\s*$", inspection))
    if not REQUIRED_PLATFORMS <= platforms:
        raise AssertionError(f"published index omits required platforms: {platforms}")
    if inspection.count("attestation-manifest") < 2:
        raise AssertionError("published index omits per-platform SBOM/provenance attestations")
    expected = {
        "org.opencontainers.image.version": version,
        "org.opencontainers.image.revision": revision,
        "io.piphi.manifest.sha256": manifest_sha256,
        "io.piphi.behaviors.sha256": behaviors_sha256,
    }
    for platform in REQUIRED_PLATFORMS:
        config = (images.get(platform) or {}).get("config") or {}
        if config.get("User") != "piphi":
            raise AssertionError(f"{platform} does not run as non-root user piphi")
        if STATE_VOLUME not in (config.get("Volumes") or {}):
            raise AssertionError(f"{platform} omits durable Bermuda state")
        if not config.get("Healthcheck"):
            raise AssertionError(f"{platform} omits the healthcheck")
        for name, value in expected.items():
            if (config.get("Labels") or {}).get(name) != value:
                raise AssertionError(f"{platform} label {name} does not match release evidence")


def command(*args: str) -> str:
    return subprocess.run(args, check=True, text=True, capture_output=True).stdout


def inspect_platform_images(image: str) -> dict[str, Any]:
    repository = image.split("@", 1)[0]
    index = json.loads(command("docker", "buildx", "imagetools", "inspect", image, "--raw"))
    images: dict[str, Any] = {}
    for manifest in index.get("manifests", []):
        platform = manifest.get("platform") or {}
        name = f"{platform.get('os')}/{platform.get('architecture')}"
        if name not in REQUIRED_PLATFORMS:
            continue
        reference = f"{repository}@{manifest['digest']}"
        command("docker", "pull", "--platform", name, reference)
        inspected = json.loads(command("docker", "image", "inspect", reference))[0]
        images[name] = {"config": inspected.get("Config") or {}}
    return images


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--behaviors-sha256", required=True)
    args = parser.parse_args()
    validate_published_image(
        command("docker", "buildx", "imagetools", "inspect", args.image),
        inspect_platform_images(args.image),
        digest=args.digest,
        version=args.version,
        revision=args.revision,
        manifest_sha256=args.manifest_sha256,
        behaviors_sha256=args.behaviors_sha256,
    )
    print("Bermuda exact digest, platforms, labels, healthcheck, SBOM, and provenance verified.")
