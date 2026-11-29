#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from typing import Any


def run(*command: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, check=check, text=True, capture_output=True)


def validate_image_metadata(
    image: str, *, version: str, revision: str, manifest_sha256: str, behaviors_sha256: str
) -> None:
    if "@sha256:" in image:
        run("docker", "pull", image)
    inspected = json.loads(run("docker", "image", "inspect", image).stdout)[0]
    config = inspected.get("Config") or {}
    labels = config.get("Labels") or {}
    if config.get("User") != "piphi":
        raise AssertionError("release image must run as piphi")
    if "/var/lib/piphi/bermuda-presence" not in (config.get("Volumes") or {}):
        raise AssertionError("release image must declare durable Bermuda state")
    if not config.get("Healthcheck"):
        raise AssertionError("release image must declare a healthcheck")
    expected = {
        "org.opencontainers.image.version": version,
        "org.opencontainers.image.revision": revision,
        "io.piphi.manifest.sha256": manifest_sha256,
        "io.piphi.behaviors.sha256": behaviors_sha256,
    }
    for name, value in expected.items():
        if labels.get(name) != value:
            raise AssertionError(f"release image label {name} does not match")


def container_status(name: str, path: str) -> int:
    script = (
        "import urllib.error,urllib.request;"
        f"r=urllib.request.Request('http://127.0.0.1:4206{path}');"
        "\ntry:\n urllib.request.urlopen(r,timeout=3); print(200)"
        "\nexcept urllib.error.HTTPError as e:\n print(e.code)"
        "\nexcept urllib.error.URLError:\n print(0)"
    )
    result = run("docker", "exec", name, "python", "-c", script, check=False)
    try:
        return int(result.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError) as exc:
        raise AssertionError(f"could not query {path}: {result.stderr}") from exc


def qualify(args: argparse.Namespace) -> dict[str, Any]:
    validate_image_metadata(
        args.image,
        version=args.version,
        revision=args.revision,
        manifest_sha256=args.manifest_sha256,
        behaviors_sha256=args.behaviors_sha256,
    )
    name = f"bermuda-release-{os.getpid()}"
    run(
        "docker", "run", "--detach", "--name", name, "--network", "none", "--read-only",
        "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16m",
        "--tmpfs", "/var/lib/piphi/bermuda-presence:rw,nosuid,nodev,noexec,uid=10001,gid=10001,size=16m",
        "--env", "PIPHI_INTEGRATION_INTERNAL_TOKEN=qualification-token", args.image,
    )
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and container_status(name, "/health") != 200:
            time.sleep(0.25)
        if container_status(name, "/health") != 200:
            raise AssertionError("network-disabled release container did not become healthy")
        protected = ("/diagnostics", "/entities", "/state", "/events", "/openapi.json", "/docs")
        for path in protected:
            if container_status(name, path) != 401:
                raise AssertionError(f"unauthenticated route did not fail closed: {path}")
        return {"status": "passed", "network": "disabled", "read_only": True, "protected_routes": len(protected)}
    finally:
        run("docker", "rm", "--force", name, check=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--behaviors-sha256", required=True)
    print(json.dumps(qualify(parser.parse_args()), sort_keys=True))
