#!/usr/bin/env python3
"""Qualify one immutable multi-arch WLED release image without hardware claims."""

from __future__ import annotations

import argparse
import json
import secrets
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

PACKAGE = Path(__file__).resolve().parents[1]
FIXTURE_IMAGE = "python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b"


def run(*args: str, check: bool = True) -> str:
    return subprocess.run(args, check=check, text=True, capture_output=True).stdout


def request_json(
    url: str, token: str | None = None, payload: dict[str, Any] | None = None
) -> tuple[int, Any]:
    body = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=body)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("X-PiPhi-Integration-Token", token)
    try:
        with urllib.request.urlopen(request, timeout=4) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")
    except (urllib.error.URLError, OSError):
        return 0, {}


def contains_state(value: Any, *, connected: bool, stale: bool) -> bool:
    if isinstance(value, dict):
        if value.get("connected") is connected and value.get("stale") is stale:
            return True
        return any(contains_state(item, connected=connected, stale=stale) for item in value.values())
    if isinstance(value, list):
        return any(contains_state(item, connected=connected, stale=stale) for item in value)
    return False


def wait_for(url: str, token: str | None, predicate: Any, timeout: float = 35) -> Any:
    deadline = time.monotonic() + timeout
    latest: Any = {}
    while time.monotonic() < deadline:
        status, latest = request_json(url, token)
        if status == 200 and predicate(latest):
            return latest
        time.sleep(0.5)
    raise SystemExit(f"timed out waiting for {url}: {latest}")


def start_fixture(name: str, network: str) -> str:
    return run(
        "docker",
        "run",
        "--detach",
        "--name",
        name,
        "--network",
        network,
        "--network-alias",
        "wled-fixture.lan",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,size=8m",
        "--mount",
        f"type=bind,src={PACKAGE / 'scripts' / 'fake_wled_server.py'},dst=/server.py,readonly",
        "--mount",
        f"type=bind,src={PACKAGE / 'tests' / 'fixtures'},dst=/fixtures,readonly",
        FIXTURE_IMAGE,
        "python",
        "/server.py",
    ).strip()


def start_runtime(name: str, network: str, volume: str, token: str, port: int, reference: str) -> str:
    return run(
        "docker",
        "run",
        "--detach",
        "--name",
        name,
        "--network",
        network,
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,size=16m",
        "--mount",
        f"type=volume,src={volume},dst=/var/lib/piphi",
        "-e",
        f"PIPHI_INTEGRATION_INTERNAL_TOKEN={token}",
        "-p",
        f"127.0.0.1:{port}:8090",
        reference,
    ).strip()


def inspect_supply_chain(reference: str, version: str, revision: str) -> list[str]:
    index = json.loads(run("docker", "buildx", "imagetools", "inspect", "--raw", reference))
    manifests = index.get("manifests", [])
    platforms = sorted(
        {
            f"{item.get('platform', {}).get('os', '')}/{item.get('platform', {}).get('architecture', '')}"
            for item in manifests
            if item.get("platform", {}).get("os") != "unknown"
        }
    )
    if not {"linux/amd64", "linux/arm64"} <= set(platforms):
        raise SystemExit(f"missing required platforms: {platforms}")
    attestations = [item for item in manifests if item.get("platform", {}).get("os") == "unknown"]
    raw = "\n".join(
        run(
            "docker",
            "buildx",
            "imagetools",
            "inspect",
            "--raw",
            f"{reference.split('@', 1)[0]}@{item['digest']}",
        )
        for item in attestations
    ).casefold()
    if "spdx" not in raw and "sbom" not in raw:
        raise SystemExit("SBOM attestation not found")
    if "slsa" not in raw and "provenance" not in raw:
        raise SystemExit("provenance attestation not found")

    run("docker", "pull", reference)
    config = json.loads(run("docker", "image", "inspect", reference))[0]["Config"]
    if config.get("User") != "10001:10001":
        raise SystemExit(f"expected UID/GID 10001:10001, found {config.get('User')!r}")
    if "/var/lib/piphi" not in (config.get("Volumes") or {}):
        raise SystemExit("image does not declare /var/lib/piphi as its state volume")
    labels = config.get("Labels") or {}
    expected = {
        "org.opencontainers.image.source": "https://github.com/PiPhi-io/piphi-apps",
        "org.opencontainers.image.revision": revision,
        "org.opencontainers.image.version": version,
    }
    if {key: labels.get(key) for key in expected} != expected:
        raise SystemExit(f"OCI labels do not match release: {labels}")
    if not config.get("Healthcheck"):
        raise SystemExit("image has no healthcheck")
    return platforms


def qualify_runtime(reference: str, port: int) -> None:
    suffix = uuid.uuid4().hex[:8]
    network = f"piphi-wled-net-{suffix}"
    fixture = f"piphi-wled-fixture-{suffix}"
    runtime = f"piphi-wled-runtime-{suffix}"
    volume = f"piphi-wled-state-{suffix}"
    token = secrets.token_urlsafe(32)
    run("docker", "network", "create", network)
    run("docker", "volume", "create", volume)
    try:
        start_fixture(fixture, network)
        start_runtime(runtime, network, volume, token, port, reference)
        base = f"http://127.0.0.1:{port}"
        wait_for(f"{base}/health", None, lambda payload: bool(payload))
        if request_json(f"{base}/entities")[0] != 401:
            raise SystemExit("unauthenticated runtime route was not denied")
        if request_json(f"{base}/entities", token)[0] != 200:
            raise SystemExit("authenticated runtime route was not accepted")
        status, configured = request_json(
            f"{base}/config",
            token,
            {"id": "exact-image", "host": "wled-fixture.lan", "poll_interval_seconds": 15},
        )
        if status != 200:
            raise SystemExit(f"fixture configuration failed: {configured}")
        wait_for(
            f"{base}/state",
            token,
            lambda payload: contains_state(payload, connected=True, stale=False),
        )

        run("docker", "rm", "--force", fixture)
        wait_for(
            f"{base}/state",
            token,
            lambda payload: contains_state(payload, connected=False, stale=True),
            timeout=40,
        )
        start_fixture(fixture, network)
        wait_for(
            f"{base}/state",
            token,
            lambda payload: contains_state(payload, connected=True, stale=False),
            timeout=40,
        )
        run(
            "docker",
            "run",
            "--rm",
            "--mount",
            f"type=volume,src={volume},dst=/state,readonly",
            FIXTURE_IMAGE,
            "python",
            "-c",
            "import json,pathlib; json.loads(pathlib.Path('/state/wled-state.json').read_text())",
        )
        run("docker", "rm", "--force", runtime)
        start_runtime(runtime, network, volume, token, port, reference)
        wait_for(f"{base}/health", None, lambda payload: bool(payload))
        if request_json(f"{base}/entities")[0] != 401:
            raise SystemExit("restarted runtime did not preserve fail-closed authentication")
        status, configured = request_json(
            f"{base}/config",
            token,
            {"id": "exact-image", "host": "wled-fixture.lan", "poll_interval_seconds": 15},
        )
        if status != 200:
            raise SystemExit(f"restart reconfiguration failed: {configured}")
        wait_for(
            f"{base}/state",
            token,
            lambda payload: contains_state(payload, connected=True, stale=False),
        )
    finally:
        run("docker", "rm", "--force", runtime, fixture, check=False)
        run("docker", "volume", "rm", "--force", volume, check=False)
        run("docker", "network", "rm", network, check=False)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("reference", help="immutable image@sha256:digest reference")
    parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--port", type=int, default=18090)
    args = parser.parse_args()
    if "@sha256:" not in args.reference:
        raise SystemExit("qualification requires an exact image@sha256:digest reference")

    platforms = inspect_supply_chain(args.reference, args.version, args.revision)
    qualify_runtime(args.reference, args.port)
    print(json.dumps({"qualified": args.reference, "platforms": platforms, "stale_recovery": True}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
