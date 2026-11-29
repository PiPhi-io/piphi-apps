#!/usr/bin/env python3
"""Verify an exact Shelly image as non-root with a read-only root filesystem."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
import urllib.error
import urllib.request
import uuid

EXACT_IMAGE = re.compile(r"^[^@\s]+/[^@\s]+@sha256:[0-9a-f]{64}$")


def run(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, check=check, text=True, capture_output=True)


def request(url: str, headers: dict[str, str] | None = None) -> tuple[int, str]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        request_value = urllib.request.Request(url, headers=headers or {})
        with opener.open(request_value, timeout=2) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def wait_for_health(url: str) -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            status, _body = request(f"{url}/health")
            if status == 200:
                return
        except OSError:
            pass
        time.sleep(0.2)
    raise SystemExit("exact image did not become healthy")


def start(image: str, name: str, volume: str) -> str:
    result = run(
        "docker",
        "run",
        "--detach",
        "--name",
        name,
        "--read-only",
        "--cap-drop",
        "ALL",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=16m",
        "--mount",
        f"type=volume,source={volume},target=/app/data",
        "--publish",
        "127.0.0.1::8090",
        "--env",
        "PIPHI_ENV=production",
        "--env",
        "PIPHI_CONTAINER_ID=exact-image",
        "--env",
        "PIPHI_INTEGRATION_INTERNAL_TOKEN=exact-image-token",
        image,
    )
    return result.stdout.strip()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("image", help="Exact tag or immutable digest to verify")
    parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument(
        "--allow-local-tag",
        action="store_true",
        help="Allow a local release-candidate tag; never use for release evidence",
    )
    args = parser.parse_args()
    if not args.allow_local_tag and not EXACT_IMAGE.fullmatch(args.image):
        raise SystemExit("release evidence requires an immutable image digest")
    suffix = uuid.uuid4().hex[:10]
    name = f"shelly-exact-{suffix}"
    volume = f"shelly-exact-{suffix}"
    run("docker", "volume", "create", volume)
    evidence: dict[str, object] = {"image": args.image}
    try:
        image_data = json.loads(run("docker", "image", "inspect", args.image).stdout)[0]
        labels = image_data["Config"]["Labels"]
        if image_data["Config"]["User"] != "10001:10001":
            raise SystemExit("exact image is not configured for uid/gid 10001")
        if labels.get("org.opencontainers.image.version") != args.version:
            raise SystemExit("exact image version label does not match")
        if labels.get("org.opencontainers.image.revision") != args.revision:
            raise SystemExit("exact image revision label does not match")

        start(args.image, name, volume)
        port = run("docker", "port", name, "8090/tcp").stdout.strip().rsplit(":", 1)[1]
        base_url = f"http://127.0.0.1:{port}"
        wait_for_health(base_url)
        inspect = json.loads(run("docker", "inspect", name).stdout)[0]
        if inspect["HostConfig"]["ReadonlyRootfs"] is not True:
            raise SystemExit("exact image root filesystem is not read-only")
        if "ALL" not in inspect["HostConfig"]["CapDrop"]:
            raise SystemExit("exact image does not drop all Linux capabilities")
        unauthenticated, _ = request(f"{base_url}/entities")
        authenticated, _ = request(
            f"{base_url}/entities",
            {
                "X-Container-Id": "exact-image",
                "X-PiPhi-Integration-Token": "exact-image-token",
            },
        )
        if unauthenticated != 401 or authenticated != 200:
            raise SystemExit("exact image runtime authentication gate failed")
        run("docker", "rm", "--force", name)

        run(
            "docker",
            "run",
            "--rm",
            "--user",
            "0:0",
            "--mount",
            f"type=volume,source={volume},target=/app/data",
            "--entrypoint",
            "sh",
            args.image,
            "-c",
            "printf corrupt-ledger-canary > /app/data/automation-actions.sqlite3",
        )
        corrupt = f"{name}-corrupt"
        start(args.image, corrupt, volume)
        deadline = time.monotonic() + 10
        corrupt_inspect: dict[str, object] = {}
        while time.monotonic() < deadline:
            corrupt_inspect = json.loads(run("docker", "inspect", corrupt).stdout)[0]
            if corrupt_inspect["State"]["Running"] is False:
                break
            time.sleep(0.2)
        if corrupt_inspect["State"]["Running"] is not False:
            raise SystemExit("corrupt persistence did not fail closed")
        logs = run("docker", "logs", corrupt, check=False).stdout
        if "corrupt-ledger-canary" in logs:
            raise SystemExit("corrupt persistence leaked file contents")
        run("docker", "rm", "--force", corrupt)
        run(
            "docker",
            "run",
            "--rm",
            "--user",
            "0:0",
            "--mount",
            f"type=volume,source={volume},target=/app/data",
            "--entrypoint",
            "sh",
            args.image,
            "-c",
            "mv /app/data/automation-actions.sqlite3 /app/data/automation-actions.sqlite3.corrupt",
        )
        recovery = f"{name}-recovery"
        start(args.image, recovery, volume)
        recovery_port = run("docker", "port", recovery, "8090/tcp").stdout.strip().rsplit(":", 1)[1]
        wait_for_health(f"http://127.0.0.1:{recovery_port}")
        run("docker", "rm", "--force", recovery)
        evidence.update(
            {
                "user": image_data["Config"]["User"],
                "read_only": True,
                "runtime_auth": "passed",
                "corrupt_persistence": "failed_closed",
                "restart_recovery": "passed",
                "version": args.version,
                "revision": args.revision,
            }
        )
        print(json.dumps(evidence, indent=2, sort_keys=True))
    finally:
        run("docker", "rm", "--force", name, check=False)
        run("docker", "rm", "--force", f"{name}-corrupt", check=False)
        run("docker", "rm", "--force", f"{name}-recovery", check=False)
        run("docker", "volume", "rm", "--force", volume, check=False)


if __name__ == "__main__":
    main()
