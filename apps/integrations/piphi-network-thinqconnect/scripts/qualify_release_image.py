#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import time
from typing import Any

from piphi_runtime_kit_python import build_runtime_auth_headers

CONTAINER_ID = "thinq-release-container"
INTERNAL_TOKEN = "thinq-release-runtime-token"
CONFIG_ID = "thinq-release-simulator"


def run(*command: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, check=check, text=True, capture_output=True)


def inspect_image(args: argparse.Namespace) -> None:
    if "@sha256:" in args.image:
        run("docker", "pull", args.image)
    inspected = json.loads(run("docker", "image", "inspect", args.image).stdout)[0]
    config = inspected.get("Config") or {}
    labels = config.get("Labels") or {}
    if config.get("User") != "piphi":
        raise AssertionError("release image must run as user piphi")
    if "/var/lib/piphi" not in (config.get("Volumes") or {}):
        raise AssertionError("release image must declare durable state")
    expected = {
        "org.opencontainers.image.version": args.version,
        "org.opencontainers.image.revision": args.revision,
        "io.piphi.manifest.sha256": args.manifest_sha256,
        "io.piphi.behaviors.sha256": args.behaviors_sha256,
    }
    for key, value in expected.items():
        if labels.get(key) != value:
            raise AssertionError(f"{key} mismatch: {labels.get(key)!r} != {value!r}")


REQUEST = r'''import base64,json,sys
from urllib.error import HTTPError
from urllib.request import Request,urlopen
method,url,headers64,payload64,expected=sys.argv[1:]
headers=json.loads(base64.b64decode(headers64)); body=base64.b64decode(payload64) if payload64 else None
try: response=urlopen(Request(url,data=body,headers=headers,method=method),timeout=5); status=response.status; content=response.read()
except HTTPError as exc: status=exc.code; content=exc.read()
if status != int(expected): raise SystemExit(f"status={status} expected={expected} body={content.decode(errors='replace')}")
print(content.decode() or '{}')'''


def request(container: str, path: str, *, method: str = "GET", headers: dict[str, str] | None = None, payload: dict[str, Any] | None = None, expected: int = 200) -> dict[str, Any]:
    body = b"" if payload is None else json.dumps(payload).encode()
    request_headers = {"Accept": "application/json", **(headers or {})}
    if body:
        request_headers["Content-Type"] = "application/json"
    completed = run(
        "docker", "exec", container, "python", "-c", REQUEST, method,
        f"http://127.0.0.1:3667{path}",
        base64.b64encode(json.dumps(request_headers).encode()).decode(),
        base64.b64encode(body).decode(), str(expected),
    )
    return json.loads(completed.stdout or "{}")


def start(image: str, container: str, volume: str) -> None:
    run(
        "docker", "run", "--detach", "--name", container, "--network", "none",
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
        "--volume", f"{volume}:/var/lib/piphi", image,
    )


def wait(container: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            request(container, "/health")
            return
        except subprocess.CalledProcessError:
            time.sleep(0.25)
    raise AssertionError(run("docker", "logs", container, check=False).stdout)


def assert_runtime(container: str, headers: dict[str, str], *, restart: bool = False) -> None:
    for path in ("/entities", "/accounts", "/events", "/diagnostics", "/ui-config", "/contract", "/openapi.json", "/docs"):
        request(container, path, expected=401)
    configured = request(
        container, "/config", method="POST", headers=headers,
        payload={
            "id": CONFIG_ID, "device_id": "sim-thinq-ac",
            "device_type": "DEVICE_AIR_CONDITIONER", "country_code": "US",
            "account_id": "thinq-account-simulator", "simulation_mode": True,
            "poll_interval_seconds": 900,
        },
    )
    if configured.get("config_id") != CONFIG_ID:
        raise AssertionError("stable config identity was not retained")
    accounts = request(container, "/accounts", headers=headers).get("accounts") or []
    if accounts[0]["account_id"] != "thinq-account-simulator":
        raise AssertionError("account model missing")
    original_headers = {**headers, "X-PiPhi-Idempotency-Key": "release-temperature-25"}
    if restart:
        replay = request(
            container, "/command", method="POST", headers=original_headers,
            payload={"device_id": "sim-thinq-ac", "command": "set_target_temperature", "args": {"temperature": 25}},
        )
        if replay.get("replayed") is not True:
            raise AssertionError(f"durable action replay was not restored: {replay}")
    command_headers = {
        **headers,
        "X-PiPhi-Idempotency-Key": "release-temperature-25-restart" if restart else "release-temperature-25",
    }
    command = request(
        container, "/command", method="POST", headers=command_headers,
        payload={"device_id": "sim-thinq-ac", "command": "set_target_temperature", "args": {"temperature": 25}},
    )
    if (command.get("result") or {}).get("simulated") is not True:
        raise AssertionError(f"simulator control did not execute: {command}")
    replay = request(
        container, "/command", method="POST", headers=command_headers,
        payload={"device_id": "sim-thinq-ac", "command": "set_target_temperature", "args": {"temperature": 25}},
    )
    if replay.get("replayed") is not True:
        raise AssertionError(f"action replay was not idempotent: {replay}")
    state = request(container, "/state?device_id=sim-thinq-ac", headers=headers)
    if "25" not in json.dumps(state):
        raise AssertionError("verified postcondition was not retained")


def qualify(args: argparse.Namespace) -> dict[str, Any]:
    inspect_image(args)
    suffix = f"{os.getpid()}-{int(time.time())}"
    container, volume = f"piphi-thinq-qualification-{suffix}", f"piphi-thinq-data-{suffix}"
    headers = dict(build_runtime_auth_headers(container_id=CONTAINER_ID, internal_token=INTERNAL_TOKEN))
    run("docker", "volume", "create", volume)
    try:
        start(args.image, container, volume); wait(container); assert_runtime(container, headers)
        run("docker", "rm", "--force", container)
        start(args.image, container, volume); wait(container); assert_runtime(container, headers, restart=True)
        return {"status": "passed", "image": args.image, "network": "none", "read_only_rootfs": True, "non_root": True, "simulator_only": True, "live_qualification": False, "restart_identity_restored": True}
    finally:
        run("docker", "rm", "--force", container, check=False)
        run("docker", "volume", "rm", "--force", volume, check=False)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True); parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True); parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--behaviors-sha256", required=True)
    return parser.parse_args()


if __name__ == "__main__":
    print(json.dumps(qualify(parse_args()), sort_keys=True))
