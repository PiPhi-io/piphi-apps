#!/usr/bin/env python3
"""Qualify an exact Tuya OCI image without credentials or physical hardware."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

TOKEN = "tuya-release-qualification-token"


def run(*command: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, check=check, capture_output=True, text=True)


def request(path: str, *, port: int, token: bool = False) -> tuple[int, dict]:
    headers = {"X-PiPhi-Integration-Token": TOKEN} if token else {}
    try:
        with urlopen(Request(f"http://127.0.0.1:{port}{path}", headers=headers), timeout=3) as response:
            return response.status, json.loads(response.read() or b"{}")
    except HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def inspect_image(args: argparse.Namespace) -> None:
    if "@sha256:" in args.image:
        run("docker", "pull", args.image)
    image = json.loads(run("docker", "image", "inspect", args.image).stdout)[0]
    config = image.get("Config") or {}
    labels = config.get("Labels") or {}
    expected = {
        "org.opencontainers.image.version": args.version,
        "org.opencontainers.image.revision": args.revision,
        "io.piphi.manifest.sha256": args.manifest_sha256,
        "io.piphi.behaviors.sha256": args.behaviors_sha256,
    }
    if config.get("User") != "piphi":
        raise AssertionError("Tuya release image must run as non-root user piphi")
    if "/var/lib/piphi" not in (config.get("Volumes") or {}):
        raise AssertionError("Tuya release image must declare persistent /var/lib/piphi")
    for name, value in expected.items():
        if labels.get(name) != value:
            raise AssertionError(f"incorrect OCI label {name}: {labels.get(name)!r}")


def qualify(args: argparse.Namespace) -> dict:
    inspect_image(args)
    suffix = f"{os.getpid()}-{int(time.time())}"
    container = f"piphi-tuya-qualification-{suffix}"
    volume = f"piphi-tuya-ledger-{suffix}"
    run("docker", "volume", "create", volume)
    try:
        run(
            "docker", "run", "--detach", "--name", container,
            "--read-only", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16m",
            "--volume", f"{volume}:/var/lib/piphi",
            "--publish", f"127.0.0.1:{args.port}:4191",
            "--env", f"PIPHI_INTEGRATION_INTERNAL_TOKEN={TOKEN}",
            args.image,
        )
        deadline = time.monotonic() + 30
        while True:
            try:
                status, health = request("/health", port=args.port)
                if status == 200:
                    break
            except (OSError, URLError, TimeoutError):
                pass
            if time.monotonic() >= deadline:
                raise AssertionError("Tuya release image did not become healthy")
            time.sleep(0.25)
        for path in ("/diagnostics", "/entities", "/state", "/events", "/manifest.json", "/openapi.json", "/docs"):
            status, _ = request(path, port=args.port)
            if status != 401:
                raise AssertionError(f"unauthenticated operational route {path} returned {status}")
        status, manifest = request("/manifest.json", port=args.port, token=True)
        if status != 200 or manifest.get("version") != args.version:
            raise AssertionError("authenticated manifest/version contract failed")
        runtime = json.loads(run("docker", "inspect", container).stdout)[0]
        if not (runtime.get("HostConfig") or {}).get("ReadonlyRootfs"):
            raise AssertionError("qualification container is not read-only")
        return {"status": "passed", "image": args.image, "version": args.version, "health": health.get("status", "ok")}
    finally:
        run("docker", "rm", "--force", container, check=False)
        run("docker", "volume", "rm", "--force", volume, check=False)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--behaviors-sha256", required=True)
    parser.add_argument("--port", type=int, default=41919)
    return parser.parse_args()


if __name__ == "__main__":
    print(json.dumps(qualify(parse_args()), sort_keys=True))
