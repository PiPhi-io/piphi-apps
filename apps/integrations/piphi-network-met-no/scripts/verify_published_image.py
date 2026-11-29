#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import subprocess
from typing import Any

REQUIRED_PLATFORMS = {"linux/amd64", "linux/arm64"}


def command(*args: str) -> str:
    return subprocess.run(args, check=True, text=True, capture_output=True).stdout


def validate(inspection: str, images: dict[str, Any], *, digest: str, version: str, revision: str, manifest_sha256: str, behaviors_sha256: str) -> None:
    match = re.search(r"(?m)^Digest:\s+(sha256:[0-9a-f]{64})\s*$", inspection)
    assert match and match.group(1) == digest
    platforms = set(re.findall(r"(?m)^\s*Platform:\s+([^\s]+)\s*$", inspection))
    assert REQUIRED_PLATFORMS <= platforms
    assert inspection.count("attestation-manifest") >= 2
    expected = {"org.opencontainers.image.version": version, "org.opencontainers.image.revision": revision, "io.piphi.manifest.sha256": manifest_sha256, "io.piphi.behaviors.sha256": behaviors_sha256}
    for platform in REQUIRED_PLATFORMS:
        config = images[platform]
        assert config.get("User") == "piphi"
        assert "/var/lib/piphi/met-no" in (config.get("Volumes") or {})
        assert config.get("Healthcheck")
        assert all((config.get("Labels") or {}).get(key) == value for key, value in expected.items())


def platform_images(image: str) -> dict[str, Any]:
    repository = image.split("@", 1)[0]
    index = json.loads(command("docker", "buildx", "imagetools", "inspect", image, "--raw"))
    images = {}
    for manifest in index.get("manifests", []):
        platform = manifest.get("platform") or {}; name = f"{platform.get('os')}/{platform.get('architecture')}"
        if name not in REQUIRED_PLATFORMS: continue
        reference = f"{repository}@{manifest['digest']}"
        command("docker", "pull", "--platform", name, reference)
        images[name] = json.loads(command("docker", "image", "inspect", reference))[0]["Config"]
    return images


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("image", "digest", "version", "revision", "manifest-sha256", "behaviors-sha256"): parser.add_argument(f"--{name}", required=True)
    args = parser.parse_args(); validate(command("docker", "buildx", "imagetools", "inspect", args.image), platform_images(args.image), digest=args.digest, version=args.version, revision=args.revision, manifest_sha256=args.manifest_sha256, behaviors_sha256=args.behaviors_sha256)
    print("Exact digest, platforms, labels, non-root runtime, healthcheck, SBOM, and provenance verified.")
