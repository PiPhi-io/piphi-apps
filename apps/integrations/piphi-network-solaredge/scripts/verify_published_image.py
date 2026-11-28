#!/usr/bin/env python3
"""Verify an exact SolarEdge multi-arch image digest and release metadata."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from typing import Any

REQUIRED_PLATFORMS = {"linux/amd64", "linux/arm64"}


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
        raise AssertionError("published index does not match the qualified digest")
    platforms = set(re.findall(r"(?m)^\s*Platform:\s+([^\s]+)\s*$", inspection))
    if not REQUIRED_PLATFORMS <= platforms:
        raise AssertionError(f"published index omits required platforms: {platforms}")
    if inspection.count("attestation-manifest") < 2:
        raise AssertionError("published index omits per-platform SBOM/provenance attestations")
    labels = {
        "org.opencontainers.image.version": version,
        "org.opencontainers.image.revision": revision,
        "io.piphi.manifest.sha256": manifest_sha256,
        "io.piphi.behaviors.sha256": behaviors_sha256,
    }
    for platform in REQUIRED_PLATFORMS:
        config = (images.get(platform) or {}).get("config") or {}
        if config.get("User") != "piphi":
            raise AssertionError(f"{platform} does not run as piphi")
        if "/var/lib/piphi" not in (config.get("Volumes") or {}):
            raise AssertionError(f"{platform} omits the only writable persistent volume")
        if not config.get("Healthcheck"):
            raise AssertionError(f"{platform} omits the image healthcheck")
        for name, expected in labels.items():
            if (config.get("Labels") or {}).get(name) != expected:
                raise AssertionError(f"{platform} label {name} does not match release evidence")


def command(*args: str) -> str:
    return subprocess.run(args, check=True, text=True, capture_output=True).stdout


def inspect_platform_images(image: str) -> dict[str, Any]:
    """Pull each platform manifest so Docker exposes its complete config.

    Buildx's ``.Image`` formatter normalizes configs to the OCI image schema and
    drops Docker's Healthcheck extension. ``docker image inspect`` retains that
    runtime metadata, so use it for the per-platform contract checks.
    """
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


def main(args: argparse.Namespace) -> None:
    inspection = command("docker", "buildx", "imagetools", "inspect", args.image)
    images = inspect_platform_images(args.image)
    validate_published_image(
        inspection, images, digest=args.digest, version=args.version,
        revision=args.revision, manifest_sha256=args.manifest_sha256,
        behaviors_sha256=args.behaviors_sha256,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="Image pinned as name@sha256:digest")
    parser.add_argument("--digest", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--behaviors-sha256", required=True)
    main(parser.parse_args())
    print("SolarEdge published image digest, platforms, labels, healthcheck, and attestations verified.")
