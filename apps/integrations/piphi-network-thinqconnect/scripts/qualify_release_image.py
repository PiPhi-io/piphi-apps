#!/usr/bin/env python3
"""Check a local image untouched, then qualify its adapter with synthetic SDK methods.

The injected phase does not exercise the vendor SDK, wire transport, or live devices.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

from piphi_runtime_kit_python import build_runtime_auth_headers

CONTAINER_ID = "thinq-release-container"
INTERNAL_TOKEN = "thinq-release-runtime-token"
CONFIG_ID = "thinq-release-lab"
DEVICE_ID = "lab-thinq-ac"
PEER = Path(__file__).resolve().parents[1] / "tests" / "release_provider_peer.py"
PEER_TARGET = "/thinq_release_peer.py"
LAB_CONFIG = {
    "id": CONFIG_ID, "device_id": DEVICE_ID, "device_type": "DEVICE_AIR_CONDITIONER",
    "country_code": "US", "access_token": "synthetic-lab-only", "poll_interval_seconds": 900,
}


def run(*command: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, check=check, text=True, capture_output=True)


def inspect_image(args: argparse.Namespace) -> None:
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


def start(image: str, container: str, *, volume: str | None = None, peer: Path | None = None) -> None:
    options = []
    command = []
    if peer is not None:
        if not peer.is_file() or not volume:
            raise AssertionError("Injected qualification requires a provider peer and durable volume")
        options = [
            "--volume", f"{volume}:/var/lib/piphi",
            "--mount", f"type=bind,src={peer},dst={PEER_TARGET},readonly",
        ]
        command = ["python", PEER_TARGET]
    run(
        "docker", "run", "--pull=never", "--detach", "--name", container, "--network", "none",
        "--env", "PIPHI_RUNTIME_MODE=managed",
        "--env", f"PIPHI_CONTAINER_ID={CONTAINER_ID}",
        "--env", f"PIPHI_INTEGRATION_INTERNAL_TOKEN={INTERNAL_TOKEN}",
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
        *options, image, *command,
    )


def wait(container: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            if request(container, "/health").get("status") != "ok":
                raise AssertionError("Driver did not report healthy")
            return
        except subprocess.CalledProcessError:
            time.sleep(0.25)
    raise AssertionError(run("docker", "logs", container, check=False).stdout)


def assert_auth(container: str) -> None:
    for scope, token in ((CONTAINER_ID, "wrong-lab-token"), ("other-lab", INTERNAL_TOKEN)):
        wrong = dict(build_runtime_auth_headers(container_id=scope, internal_token=token))
        request(container, "/discover", method="POST", headers=wrong,
                payload={"simulation_mode": True}, expected=401)
        request(container, "/accounts", headers=wrong, expected=401)
    for path in ("/entities", "/accounts", "/events", "/diagnostics", "/ui-config", "/contract", "/openapi.json", "/docs"):
        request(container, path, expected=401)


def assert_legacy_rejected(container: str, headers: dict[str, str]) -> None:
    for path in ("/discover", "/config"):
        for flag in (True, False):
            response = request(
                container, path, method="POST", headers=headers,
                payload={**LAB_CONFIG, "simulation_mode": flag}, expected=422,
            )
            if not any(error.get("loc") == ["body", "simulation_mode"] for error in response["detail"]):
                raise AssertionError("Legacy setting did not cause validation failure")
            if LAB_CONFIG["access_token"] in json.dumps(response):
                raise AssertionError("Validation reflected the lab credential")
    if request(container, "/accounts", headers=headers)["accounts"] != []:
        raise AssertionError("Rejected config enrolled an account")


def check_peer_trace(output: str) -> None:
    calls = [line.removeprefix("THINQ_LAB ") for line in output.splitlines() if line.startswith("THINQ_LAB ")]
    if (calls.count("list") != 1 or calls.count("list,limited") != 1
            or calls.count("list,status,profile") < 2
            or set(calls) != {"list", "list,limited", "list,status,profile"}):
        raise AssertionError("Missing or unexpected adapter reads, I/O or attempted write")


def assert_runtime(container: str, headers: dict[str, str], *, previous_account: str | None = None) -> str:
    discovered = request(
        container, "/discover", method="POST", headers=headers,
        payload={key: LAB_CONFIG[key] for key in ("country_code", "access_token")},
    )
    if [device["device_id"] for device in discovered["devices"]] != [DEVICE_ID]:
        raise AssertionError("External lab peer was not discovered")
    device = discovered["devices"][0]
    if device["device_type"] != LAB_CONFIG["device_type"] or device["model"] != "Lab DualCool":
        raise AssertionError("Adapter did not map nested SDK device information")
    account = discovered["accounts"][0]["account_id"]
    if not account or (previous_account is not None and account != previous_account):
        raise AssertionError("Discovery identity changed across restart")
    configured = request(container, "/config", method="POST", headers=headers,
                         payload={**LAB_CONFIG, "account_id": account})
    if configured.get("config_id") != CONFIG_ID:
        raise AssertionError("stable config identity was not retained")
    limited = request(
        container, "/config", method="POST", headers=headers, expected=429,
        payload={**LAB_CONFIG, "access_token": "synthetic-lab-limited"},
    )
    detail = limited["detail"]
    if (detail["code"] != "rate_limited" or detail["retryable"] is not True
            or detail["existing_config_preserved"] is not True or "synthetic-" in json.dumps(limited)):
        raise AssertionError("SDK status failure was not safely classified")
    entity, = request(container, "/entities", headers=headers)["entities"]
    if "air_flow" not in entity["metadata"]["device_profile"]["observed_resources"]:
        raise AssertionError("Missing resource from SDK profile")
    accounts = request(container, "/accounts", headers=headers).get("accounts") or []
    if [entry["account_id"] for entry in accounts] != [account]:
        raise AssertionError("account model missing")
    wrong = dict(build_runtime_auth_headers(container_id=CONTAINER_ID, internal_token="wrong-lab-token"))
    request(container, "/accounts", headers=wrong, expected=401)
    blocked = request(
        container, "/command", method="POST", headers=headers, expected=409,
        payload={"device_id": DEVICE_ID, "command": "set_target_temperature", "args": {"temperature": 25}},
    )
    if blocked["detail"]["code"] != "live_write_unverified":
        raise AssertionError("Expected the live write policy to block a valid control")

    def refresh(key: str, replayed: bool | None) -> None:
        result = request(
            container, "/command", method="POST",
            headers={**headers, "X-PiPhi-Idempotency-Key": key},
            payload={"device_id": DEVICE_ID, "command": "refresh"},
            expected=409 if replayed is None else 200,
        )
        if replayed is None:
            if result.get("detail") != "ThinQ refresh scope changed":
                raise AssertionError("Expected a refresh generation conflict")
            return
        if (result.get("replayed") is not replayed or result.get("command") != "refresh"
                or result.get("device_id") != DEVICE_ID or result.get("status") != "ok"):
            raise AssertionError("Unexpected read-only refresh or ledger replay")

    key = "lab-refresh"
    if previous_account is not None:
        refresh(key, replayed=None)
        key = "lab-refresh-new"
    refresh(key, replayed=False)
    refresh(key, replayed=True)
    state = request(container, f"/state?device_id={DEVICE_ID}", headers=headers)
    entry = state["entries"][CONFIG_ID]
    if entry["device_id"] != DEVICE_ID or entry["latest_state"]["target_temperature"] != 22:
        raise AssertionError("Unexpected lab identity or changed temperature")
    return account


def qualify(args: argparse.Namespace) -> dict[str, Any]:
    if not PEER.is_file() or PEER.is_symlink():
        raise AssertionError("Missing or invalid external ThinQ lab peer")
    inspect_image(args)
    suffix = f"{os.getpid()}-{int(time.time())}"
    container, volume = f"piphi-thinq-qualification-{suffix}", f"piphi-thinq-data-{suffix}"
    headers = dict(build_runtime_auth_headers(container_id=CONTAINER_ID, internal_token=INTERNAL_TOKEN))
    untouched = f"{container}-untouched"
    try:
        start(args.image, untouched)
        wait(untouched)
        assert_auth(untouched)
        assert_legacy_rejected(untouched, headers)
    finally:
        run("docker", "rm", "--force", "--volumes", untouched, check=False)

    run("docker", "volume", "create", volume)
    try:
        start(args.image, container, volume=volume, peer=PEER)
        wait(container)
        assert_auth(container)
        account = assert_runtime(container, headers)
        check_peer_trace(run("docker", "logs", container).stdout)
        run("docker", "rm", "--force", container)
        start(args.image, container, volume=volume, peer=PEER)
        wait(container)
        assert_auth(container)
        assert_runtime(container, headers, previous_account=account)
        check_peer_trace(run("docker", "logs", container).stdout)
        return {
            "status": "passed", "image": args.image, "network": "none",
            "read_only_rootfs": True, "non_root": True, "live_qualification": False,
            "untouched_image": {"startup": True, "auth_required": True, "legacy_rejected": True},
            "injected_provider_lab": {
                "boundary": "synthetic_sdk_methods", "production_adapter": True,
                "vendor_sdk_exercised": False, "vendor_transport_exercised": False,
                "list_status_profile": True, "rate_limit_preserves_config": True,
                "read_only_peer": True, "writes_blocked": True, "config_reapplied": True,
                "stable_identity": True, "same_generation_refresh_replay": True,
                "old_generation_rejected": True, "new_generation_refresh": True,
            },
        }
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
