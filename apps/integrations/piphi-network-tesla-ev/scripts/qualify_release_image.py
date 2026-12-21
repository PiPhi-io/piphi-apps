#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from piphi_runtime_kit_python import build_runtime_auth_headers

CONFIG_ID = "79b03b18-cd14-49bc-8656-190025882d87"
CONTAINER_ID = "cf085bda-ceac-4817-8694-3be005d8b039"
INTEGRATION_ID = "e835e64d-250d-4bd5-8824-e36930b68b6a"
INTERNAL_TOKEN = "tesla-release-runtime-token"
PEERS = Path(__file__).resolve().parents[1] / "tests_python"
DATA = "/var/lib/piphi/tesla-ev"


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


def start(image: str, container: str, *, injected_volume: str | None = None, legacy: bool = False,
          next_sample: bool = False) -> None:
    options: list[str] = []
    command: list[str] = []
    if legacy:
        options.extend(["--env", "PIPHI_TESLA_FAKE_FLEET=release-qualification-v1"])
    elif injected_volume:
        for filename in ("fake_fleet.py", "image_peer.py"):
            options.extend(["--mount", f"type=bind,src={PEERS / filename},dst=/opt/{filename},readonly"])
        options.extend([
            "--volume", f"{injected_volume}:{DATA}",
            "--env", f"PIPHI_TESLA_DATA_DIR={DATA}/injected-lab",
            "--env", f"LAB_CONFIG_ID={CONFIG_ID}",
            "--env", f"LAB_NEXT_SAMPLE={int(next_sample)}",
            "--env", "PIPHI_TESLA_CLIENT_ID=fixture-client",
            "--env", "PIPHI_TESLA_CLIENT_SECRET=fixture-secret",
            "--env", "PIPHI_TESLA_REDIRECT_URI=https://fixture.invalid/oauth/callback",
        ])
        command = ["python", "-B", "/opt/image_peer.py"]
    run(
        "docker", "run", "--detach", "--name", container, "--network", "none",
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
        "--env", f"PIPHI_INTEGRATION_INTERNAL_TOKEN={INTERNAL_TOKEN}",
        "--env", f"PIPHI_CONTAINER_ID={CONTAINER_ID}",
        "--env", f"PIPHI_INTEGRATION_ID={INTEGRATION_ID}",
        "--env", "PIPHI_RUNTIME_MODE=managed",
        *options, image, *command,
    )


def assert_legacy_rejected(container: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        state = json.loads(run("docker", "inspect", "--format", "{{json .State}}", container).stdout)
        if state["Status"] == "exited":
            logs = run("docker", "logs", container)
            if state["ExitCode"] != 0 and "PIPHI_TESLA_FAKE_FLEET is unsupported" in logs.stdout + logs.stderr:
                return
            break
        time.sleep(0.25)
    raise AssertionError("legacy simulation request did not fail for the expected reason")


def wait(container: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            if request_json(container, "/health").get("status") != "ok":
                raise AssertionError("unhealthy Tesla runtime")
            return
        except subprocess.CalledProcessError:
            time.sleep(0.25)
    raise AssertionError(run("docker", "logs", container, check=False).stdout)


def protected_routes_fail_closed(container: str) -> None:
    for path in ("/state", "/entities", "/events", "/diagnostics", "/ui-config", "/docs", "/openapi.json"):
        request_json(container, path, expected=401)
    request_json(container, "/config", method="POST", payload={}, expected=401)
    request_json(container, "/command", method="POST", payload={}, expected=401)
    request_json(container, "/state", headers={"X-PiPhi-Integration-Token": INTERNAL_TOKEN}, expected=401)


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
            "id": CONFIG_ID, "config_id": CONFIG_ID, "container_id": CONTAINER_ID,
            "integration_id": INTEGRATION_ID, "oauth_session": callback["oauth_session"], "region": "na",
            "read_only": False, "enable_wake": True, "include_location": False,
        },
    )
    entities = request_json(container, "/entities", headers=headers)["entities"]
    if len(entities) != 1 or not entities[0]["deviceId"].startswith("tesla-vehicle-"):
        raise AssertionError(f"stable vehicle identity missing: {entities}")
    return CONFIG_ID, entities[0]["deviceId"]


def assert_runtime(container: str, headers: dict[str, str], *, restored_device: str | None = None) -> str:
    protected_routes_fail_closed(container)
    if restored_device is None:
        config_id, device_id = configure(container, headers)
    else:
        entities = request_json(container, "/entities", headers=headers)["entities"]
        if len(entities) != 1 or entities[0]["deviceId"] != restored_device:
            raise AssertionError("vehicle identity did not survive restart")
        config_id, device_id = CONFIG_ID, entities[0]["deviceId"]
    state = request_json(container, "/state", headers=headers)
    rendered = json.dumps(state, sort_keys=True)
    for canary in ("fixture-secret", "fixture-account-subject", "injected-lab-subject",
                   "injected-lab-refresh", "5YJ3E1EA7LF000001", "33.4", "-84.4"):
        if canary in rendered:
            raise AssertionError(f"sensitive canary crossed state: {canary}")
    command_headers = {**headers, "X-PiPhi-Idempotency-Key": "qualification-refresh-1"}
    command = request_json(
        container, "/command", method="POST", headers=command_headers,
        payload={"command": "refresh", "config_id": config_id, "device_id": device_id, "params": {}},
    )
    if command.get("status") != "succeeded" or command.get("replayed") is not (restored_device is not None):
        raise AssertionError(f"refresh did not complete: {command}")
    replay = request_json(
        container, "/command", method="POST", headers=command_headers,
        payload={"command": "refresh", "config_id": config_id, "device_id": device_id, "params": {}},
    )
    if replay.get("replayed") is not True:
        raise AssertionError("action idempotency was not durable")
    if restored_device is not None:
        # A replay alone cannot prove that restored credentials still work.
        fresh = request_json(
            container, "/command", method="POST",
            headers={**headers, "X-PiPhi-Idempotency-Key": "qualification-refresh-2"},
            payload={"command": "refresh", "config_id": config_id, "device_id": device_id, "params": {}},
        )
        if fresh.get("status") != "succeeded" or fresh.get("replayed") is not False:
            raise AssertionError("fresh refresh failed after restart")
    return device_id


def assert_removal(container: str, headers: dict[str, str], *, retry: bool) -> None:
    nested = {
        "id": CONFIG_ID, "config_id": CONFIG_ID, "container_id": CONTAINER_ID,
        "integration_id": INTEGRATION_ID, "region": "na", "include_location": False,
        "read_only": False, "enable_wake": True,
    }
    if retry and request_json(container, "/entities", headers=headers)["entities"]:
        raise AssertionError("Removed vehicle reappeared after restart")
    result = request_json(container, "/deconfigure", method="POST", headers=headers,
                          payload={"config_id": CONFIG_ID, "config": nested})
    if result.get("removed") is not (not retry) or request_json(container, "/entities", headers=headers)["entities"]:
        raise AssertionError("Unexpected Tesla removal receipt or remaining vehicle")


def telemetry_evidence(container: str, device_id: str) -> dict[str, bool]:
    # Delivery runs in a background task. Its exceptions do not fail /command.
    result = run("docker", "exec", container, "python", "-c",
                 "from pathlib import Path; print(Path('/tmp/tesla-telemetry.json').read_text())")
    return validate_receipts(json.loads(result.stdout), device_id)


def validate_receipts(receipts: list[dict[str, Any]], device_id: str) -> dict[str, bool]:
    if (sorted(item["group"] for item in receipts) != ["climate", "summary", "vehicle"]
            or any(item["device_id"] != device_id for item in receipts)):
        raise AssertionError("Missing, duplicate or mistargeted Tesla telemetry")
    summary = next(item for item in receipts if item["group"] == "summary")
    return {"sample_time": all(item["checks"]["sample_time"] is True for item in receipts),
            "online": summary["checks"]["online"] is True}


def qualify(args: argparse.Namespace) -> dict[str, Any]:
    inspect_image(args.image, args)
    suffix = f"{os.getpid()}-{int(time.time())}"
    container, volume = f"piphi-tesla-qualification-{suffix}", f"piphi-tesla-data-{suffix}"
    headers = dict(build_runtime_auth_headers(container_id=CONTAINER_ID, internal_token=INTERNAL_TOKEN))
    run("docker", "volume", "create", volume)
    try:
        start(args.image, container)
        wait(container)
        protected_routes_fail_closed(container)
        if request_json(container, "/entities", headers=headers)["entities"] != []:
            raise AssertionError("untouched image exposed unexpected Tesla vehicles")
        run("docker", "rm", "--force", "--volumes", container)

        start(args.image, container, legacy=True)
        assert_legacy_rejected(container)
        run("docker", "rm", "--force", "--volumes", container)

        start(args.image, container, injected_volume=volume)
        wait(container)
        device_id = assert_runtime(container, headers)
        evidence = [telemetry_evidence(container, device_id)]
        run("docker", "rm", "--force", container)
        start(args.image, container, injected_volume=volume, next_sample=True)
        wait(container)
        assert_runtime(container, headers, restored_device=device_id)
        evidence.append(telemetry_evidence(container, device_id))
        assert_removal(container, headers, retry=False)
        run("docker", "rm", "--force", container)
        start(args.image, container, injected_volume=volume)
        wait(container)
        assert_removal(container, headers, retry=True)
        for checks in evidence:
            if checks != {"sample_time": True, "online": True}:
                raise AssertionError(f"Fleet measurement mismatch: {checks}")
        return {
            "status": "passed", "image": args.image, "network": "none", "read_only_rootfs": True,
            "untouched_startup": True, "legacy_simulation_rejected": True,
            "injected_peer": "test-only Fleet/OAuth HTTPX transport (read-only bind mounts)",
            "live_account_qualification": False, "restart_persistence": True,
            "telemetry_verified": True, "removal_persisted": True,
        }
    finally:
        run("docker", "rm", "--force", "--volumes", container, check=False)
        run("docker", "volume", "rm", "--force", volume, check=False)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True); parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True); parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--behaviors-sha256", required=True)
    return parser.parse_args()


if __name__ == "__main__":
    print(json.dumps(qualify(parse_args()), sort_keys=True))
