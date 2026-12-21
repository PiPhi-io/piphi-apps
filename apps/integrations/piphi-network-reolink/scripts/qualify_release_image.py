from __future__ import annotations

import argparse
import json
import secrets
import subprocess
import time
import urllib.error
import urllib.request


def run(*args: str) -> str:
    return subprocess.run(args, check=True, text=True, capture_output=True).stdout


def inspect_index(reference: str) -> dict:
    return json.loads(run("docker", "buildx", "imagetools", "inspect", "--raw", reference))


def http_status(url: str, token: str | None = None) -> int:
    request = urllib.request.Request(url)
    if token:
        request.add_header("X-PiPhi-Integration-Token", token)
        request.add_header("X-Container-Id", "reolink-qualification")
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (urllib.error.URLError, OSError):
        return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("reference", help="immutable image@sha256:digest reference")
    parser.add_argument("--port", type=int, default=14225)
    args = parser.parse_args()
    if "@sha256:" not in args.reference:
        raise SystemExit("qualification requires an exact image@sha256:digest reference")

    index = inspect_index(args.reference)
    manifests = index.get("manifests", [])
    platforms = {
        (item.get("platform") or {}).get("os", "")
        + "/"
        + (item.get("platform") or {}).get("architecture", "")
        for item in manifests
        if (item.get("platform") or {}).get("os") != "unknown"
    }
    if not {"linux/amd64", "linux/arm64"} <= platforms:
        raise SystemExit(f"missing required platforms: {platforms}")

    attestations = [
        item
        for item in manifests
        if (item.get("platform") or {}).get("os") == "unknown"
        or "attestation" in json.dumps(item).casefold()
    ]
    if not attestations:
        raise SystemExit("no OCI attestation manifests found")
    raw_attestations = "\n".join(
        run(
            "docker",
            "buildx",
            "imagetools",
            "inspect",
            "--raw",
            f"{args.reference.split('@', 1)[0]}@{item['digest']}",
        )
        for item in attestations
    ).casefold()
    if "spdx" not in raw_attestations and "sbom" not in raw_attestations:
        raise SystemExit("SBOM attestation not found")
    if "slsa" not in raw_attestations and "provenance" not in raw_attestations:
        raise SystemExit("provenance attestation not found")

    run("docker", "pull", args.reference)
    image = json.loads(run("docker", "image", "inspect", args.reference))[0]
    config = image["Config"]
    if config.get("User") in {None, "", "0", "root"}:
        raise SystemExit("image must configure a non-root user")
    labels = config.get("Labels") or {}
    required_labels = {
        "org.opencontainers.image.source",
        "org.opencontainers.image.revision",
        "org.opencontainers.image.version",
    }
    if not required_labels <= labels.keys():
        raise SystemExit(f"missing OCI labels: {required_labels - labels.keys()}")
    if not config.get("Healthcheck"):
        raise SystemExit("image has no healthcheck")

    token = secrets.token_urlsafe(32)
    container_id = run(
        "docker",
        "run",
        "--detach",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,size=16m",
        "--tmpfs",
        "/app/data:rw,nosuid,nodev,noexec,size=16m,uid=65532,gid=65532,mode=0700",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "-e",
        f"PIPHI_INTEGRATION_INTERNAL_TOKEN={token}",
        "-e",
        "PIPHI_CONTAINER_ID=reolink-qualification",
        "-p",
        f"127.0.0.1:{args.port}:4225",
        args.reference,
    ).strip()
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and http_status(f"http://127.0.0.1:{args.port}/health") != 200:
            time.sleep(0.5)
        if http_status(f"http://127.0.0.1:{args.port}/health") != 200:
            raise SystemExit("container health route did not become ready")
        if http_status(f"http://127.0.0.1:{args.port}/entities") != 401:
            raise SystemExit("unauthenticated runtime route was not denied")
        if http_status(f"http://127.0.0.1:{args.port}/entities", token) != 200:
            raise SystemExit("authenticated runtime route was not accepted")
    finally:
        subprocess.run(["docker", "rm", "--force", container_id], check=False)
    print(json.dumps({"qualified": args.reference, "platforms": sorted(platforms)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
