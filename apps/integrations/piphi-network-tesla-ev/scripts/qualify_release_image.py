#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from piphi_runtime_kit_python import build_runtime_auth_headers

CONFIG_ID = "tesla-release-qualification"
CONTAINER_ID = "tesla-release-container"
INTERNAL_TOKEN = "tesla-release-runtime-token"
SCENARIO = "release-qualification-v1"


def run(*command: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, check=check, text=True, capture_output=True)


def inspect_image(image: str, args: argparse.Namespace) -> None:
    if "@sha256:" in image:
        run("docker", "pull", image)
    inspected = json.loads(run("docker", "image", "inspect", image).stdout)[0]
    config = inspected.get("Config") or {}
    labels = config.get("Labels") or {}
    if config.get("User") != "piphi":
        raise AssertionError("release image must run as user piphi")
    if "/var/lib/piphi/tesla-ev" not in (config.get("Volumes") or {}):
        raise AssertionError("release image must declare durable Tesla state")
    expected = {
        "org.opencontainers.image.version": args.version,
        "org.opencontainers.image.revision": args.revision,
        "io.piphi.manifest.sha256": args.manifest_sha256,
        "io.piphi.behaviors.sha256": args.behaviors_sha256,
    }
    for key, value in expected.items():
        if labels.get(key) != value:
            raise AssertionError(f"{key} mismatch: {labels.get(key)!r} != {value!r}")


_REQUEST = r'''
import base64,json,sys
from urllib.error import HTTPError
from urllib.request import Request,urlopen
method,url,headers64,payload64,expected=sys.argv[1:]
headers=json.loads(base64.b64decode(headers64)); body=base64.b64decode(payload64) if payload64 else None
request=Request(url,data=body,headers=headers,method=method)
try: response=urlopen(request,timeout=5); status=response.status; content=response.read()
except HTTPError as exc: status=exc.code; content=exc.read()
if status != int(expected): raise SystemExit(f"status={status} expected={expected} body={content.decode(errors='replace')}")
print(content.decode() or '{}')
'''


def request_json(container: str, path: str, *, method: str = "GET", headers: dict[str, str] | None = None, payload: dict[str, Any] | None = None, expected: int = 200) -> dict[str, Any]:
    request_headers = {"Accept": "application/json", **(headers or {})}
    body = b"" if payload is None else json.dumps(payload).encode()
    if body:
        request_headers["Content-Type"] = "application/json"
    result = run(
        "docker", "exec", container, "python", "-c", _REQUEST, method,
        f"http://127.0.0.1:3090{path}",
        base64.b64encode(json.dumps(request_headers).encode()).decode(),
        base64.b64encode(body).decode(), str(expected),
    )
    value = json.loads(result.stdout or "{}")
    if not isinstance(value, dict):
        raise AssertionError(f"{path} did not return an object")
    return value


def start(image: str, container: str, volume: str) -> None:
    run(
        "docker", "run", "--detach", "--name", container, "--network", "none",
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
        "--volume", f"{volume}:/var/lib/piphi/tesla-ev",
        "--env", f"PIPHI_INTEGRATION_INTERNAL_TOKEN={INTERNAL_TOKEN}",
        "--env", f"PIPHI_TESLA_FAKE_FLEET={SCENARIO}",
        "--env", "PIPHI_TESLA_CLIENT_ID=fixture-client",
        "--env", "PIPHI_TESLA_CLIENT_SECRET=fixture-secret",
        "--env", "PIPHI_TESLA_REDIRECT_URI=http://fixture.invalid/oauth/callback",
        image,
    )


def wait(container: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            request_json(container, "/health")
            return
        except subprocess.CalledProcessError:
            time.sleep(0.25)
    raise AssertionError(run("docker", "logs", container, check=False).stdout)


def protected_routes_fail_closed(container: str) -> None:
    for path in ("/state", "/entities", "/events", "/diagnostics", "/ui-config", "/docs", "/openapi.json"):
        request_json(container, path, expected=401)
    request_json(container, "/config", method="POST", payload={}, expected=401)
    request_json(container, "/command", method="POST", payload={}, expected=401)


def configure(container: str, headers: dict[str, str]) -> tuple[str, str]:
    started = request_json(
        container, "/oauth/start", method="POST", headers=headers,
        payload={"region": "na", "include_location": False, "enable_wake": True},
    )
    state = parse_qs(urlparse(started["authorization_url"]).query)["state"][0]
    callback = request_json(container, f"/oauth/callback?state={state}&code=fixture-code")
    request_json(
        container, "/config", method="POST", headers=headers,
        payload={
            "id": CONFIG_ID, "oauth_session": callback["oauth_session"], "region": "na",
            "read_only": False, "enable_wake": True, "include_location": False,
        },
    )
    entities = request_json(container, "/entities", headers=headers)["entities"]
    if len(entities) != 1 or not entities[0]["deviceId"].startswith("tesla-vehicle-"):
        raise AssertionError(f"stable vehicle identity missing: {entities}")
    return CONFIG_ID, entities[0]["deviceId"]


def assert_runtime(container: str, headers: dict[str, str], *, configure_account: bool) -> None:
    protected_routes_fail_closed(container)
    if configure_account:
        config_id, device_id = configure(container, headers)
    else:
        entities = request_json(container, "/entities", headers=headers)["entities"]
        config_id, device_id = CONFIG_ID, entities[0]["deviceId"]
    state = request_json(container, "/state", headers=headers)
    rendered = json.dumps(state, sort_keys=True)
    for canary in ("fixture-secret", "fixture-account-subject", "5YJ3E1EA7LF000001", "33.4", "-84.4"):
        if canary in rendered:
            raise AssertionError(f"sensitive canary crossed state: {canary}")
    command_headers = {**headers, "X-PiPhi-Idempotency-Key": "qualification-refresh-1"}
    command = request_json(
        container, "/command", method="POST", headers=command_headers,
        payload={"command": "refresh", "config_id": config_id, "device_id": device_id, "params": {}},
    )
    if command.get("status") != "succeeded":
        raise AssertionError(f"refresh did not complete: {command}")
    replay = request_json(
        container, "/command", method="POST", headers=command_headers,
        payload={"command": "refresh", "config_id": config_id, "device_id": device_id, "params": {}},
    )
    if replay.get("replayed") is not True:
        raise AssertionError("action idempotency was not durable")


def qualify(args: argparse.Namespace) -> dict[str, Any]:
    inspect_image(args.image, args)
    suffix = f"{os.getpid()}-{int(time.time())}"
    container, volume = f"piphi-tesla-qualification-{suffix}", f"piphi-tesla-data-{suffix}"
    headers = dict(build_runtime_auth_headers(container_id=CONTAINER_ID, internal_token=INTERNAL_TOKEN))
    run("docker", "volume", "create", volume)
    try:
        start(args.image, container, volume); wait(container); assert_runtime(container, headers, configure_account=True)
        run("docker", "rm", "--force", container)
        start(args.image, container, volume); wait(container); assert_runtime(container, headers, configure_account=False)
        return {"status": "passed", "image": args.image, "network": "none", "read_only_rootfs": True, "simulator": SCENARIO, "live_account_qualification": False, "restart_persistence": True}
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
