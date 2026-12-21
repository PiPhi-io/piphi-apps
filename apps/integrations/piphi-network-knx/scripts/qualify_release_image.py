#!/usr/bin/env python3
"""Qualify the exact KNX image without granting it network access."""

from __future__ import annotations

import argparse
import json
import subprocess
import time
import uuid
from typing import Any

QUALIFICATION_TOKEN = "knx-release-qualification-token"
SOURCE = "https://github.com/PiPhi-io/piphi-apps"


def _run(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, check=check, capture_output=True, text=True)


def inspect_image(image: str) -> dict[str, Any]:
    if "@sha256:" in image:
        _run("docker", "pull", image)
    inspected = json.loads(_run("docker", "image", "inspect", image).stdout)
    if not isinstance(inspected, list) or len(inspected) != 1:
        raise AssertionError("docker image inspect must return exactly one image")
    return inspected[0]


def validate_image_metadata(
    inspected: dict[str, Any],
    *,
    version: str,
    revision: str,
    manifest_sha256: str,
    behaviors_sha256: str,
    source: str = SOURCE,
) -> None:
    config = inspected.get("Config") or {}
    image_user = str(config.get("User") or "").strip()
    if image_user in {"", "0", "root", "0:0"}:
        raise AssertionError(f"release image must run as non-root, got {image_user!r}")
    labels = config.get("Labels") or {}
    expected = {
        "org.opencontainers.image.source": source,
        "org.opencontainers.image.revision": revision,
        "org.opencontainers.image.version": version,
        "io.piphi.contract.manifest-sha256": manifest_sha256,
        "io.piphi.contract.behaviors-sha256": behaviors_sha256,
    }
    for name, value in expected.items():
        if labels.get(name) != value:
            raise AssertionError(
                f"release image label {name} must be {value!r}, got {labels.get(name)!r}"
            )
    healthcheck = json.dumps(config.get("Healthcheck") or {})
    if "127.0.0.1:{runtime_port()}/ready" not in healthcheck:
        raise AssertionError("release image healthcheck must use the readiness route")


def _container_request(
    container: str, path: str, *, token: str | None = None
) -> tuple[int, dict[str, Any]]:
    code = """
import json, sys, urllib.error, urllib.request
from piphi_network_knx.settings import runtime_port
headers = {}
if sys.argv[2]:
    headers['X-PiPhi-Integration-Token'] = sys.argv[2]
    headers['X-Container-Id'] = 'knx-qualification'
url = f'http://127.0.0.1:{runtime_port()}' + sys.argv[1]
request = urllib.request.Request(url, headers=headers)
try:
    response = urllib.request.urlopen(request, timeout=2)
    status = response.status
    body = json.load(response)
except urllib.error.HTTPError as error:
    status = error.code
    body = json.load(error)
print(json.dumps({'status': status, 'body': body}))
"""
    result = _run(
        "docker",
        "exec",
        container,
        "python",
        "-c",
        code,
        path,
        token or "",
    )
    payload = json.loads(result.stdout)
    return int(payload["status"]), payload["body"]


def _wait_ready(container: str, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            status, body = _container_request(container, "/ready")
            if status == 200 and body.get("status") == "ready":
                return
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
            last_error = exc
        time.sleep(0.2)
    raise RuntimeError(f"runtime did not become ready: {last_error}")


def qualify(
    image: str,
    *,
    timeout: float,
    version: str,
    revision: str,
    manifest_sha256: str,
    behaviors_sha256: str,
) -> None:
    inspected = inspect_image(image)
    validate_image_metadata(
        inspected,
        version=version,
        revision=revision,
        manifest_sha256=manifest_sha256,
        behaviors_sha256=behaviors_sha256,
    )
    container = f"piphi-knx-qualification-{uuid.uuid4().hex[:12]}"
    started = False
    try:
        _run(
            "docker",
            "run",
            "--detach",
            "--name",
            container,
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--tmpfs",
            "/app/data:rw,noexec,nosuid,size=16m,uid=10001,gid=10001,mode=0700",
            "--env",
            f"PIPHI_INTEGRATION_INTERNAL_TOKEN={QUALIFICATION_TOKEN}",
            "--env",
            "PIPHI_CONTAINER_ID=knx-qualification",
            image,
        )
        started = True
        _wait_ready(container, timeout)
        container_inspect = json.loads(_run("docker", "inspect", container).stdout)[0]
        host_config = container_inspect["HostConfig"]
        assert host_config["ReadonlyRootfs"] is True
        assert host_config["NetworkMode"] == "none"
        assert "ALL" in (host_config.get("CapDrop") or [])
        assert "no-new-privileges:true" in (host_config.get("SecurityOpt") or [])
        assert _run("docker", "exec", container, "id", "-u").stdout.strip() == "10001"
        assert _run("docker", "exec", container, "id", "-g").stdout.strip() == "10001"
        read_only_probe = _run(
            "docker", "exec", container, "touch", "/read-only-proof", check=False
        )
        assert read_only_probe.returncode != 0
        _run("docker", "exec", container, "sh", "-c", "umask 077; echo ok > /app/data/write-proof")

        health_status, health = _container_request(container, "/health")
        assert health_status == 200
        assert health.get("status") == "ok" or health.get("ok") is True
        denied_status, denied = _container_request(container, "/entities")
        assert denied_status == 401
        assert denied == {"detail": "invalid runtime identity"}
        allowed_status, allowed = _container_request(
            container, "/entities", token=QUALIFICATION_TOKEN
        )
        assert allowed_status == 200
        assert "entities" in allowed
        print(f"release_image_qualification=passed image={image}")
    except Exception:
        if started:
            subprocess.run(["docker", "logs", container], check=False)
        raise
    finally:
        if started:
            subprocess.run(
                ["docker", "rm", "--force", container],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--behaviors-sha256", required=True)
    args = parser.parse_args()
    qualify(
        args.image,
        timeout=args.timeout,
        version=args.version,
        revision=args.revision,
        manifest_sha256=args.manifest_sha256,
        behaviors_sha256=args.behaviors_sha256,
    )


if __name__ == "__main__":
    main()
