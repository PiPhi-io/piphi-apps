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

CONFIG_ID = "aqara-release-qualification"
CONTAINER_ID = "aqara-release-container"
INTERNAL_TOKEN = "aqara-release-runtime-token"
SCENARIO = "release-qualification-v1"


def run(*command: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, check=check, text=True, capture_output=True)


def inspect_image(image: str, args: argparse.Namespace) -> None:
    if "@sha256:" in image:
        run("docker", "pull", image)
    config = json.loads(run("docker", "image", "inspect", image).stdout)[0].get("Config") or {}
    if config.get("User") != "piphi":
        raise AssertionError("release image must run as user piphi")
    if "/var/lib/piphi/aqara" not in (config.get("Volumes") or {}):
        raise AssertionError("release image must declare durable Aqara state")
    if not config.get("Healthcheck"):
        raise AssertionError("release image must declare a healthcheck")
    labels = config.get("Labels") or {}
    expected = {
        "org.opencontainers.image.version": args.version,
        "org.opencontainers.image.revision": args.revision,
        "io.piphi.manifest.sha256": args.manifest_sha256,
        "io.piphi.behaviors.sha256": args.behaviors_sha256,
    }
    for key, value in expected.items():
        if labels.get(key) != value:
            raise AssertionError(f"{key} mismatch")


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
    result = run("docker", "exec", container, "python", "-c", _REQUEST, method, f"http://127.0.0.1:3671{path}", base64.b64encode(json.dumps(request_headers).encode()).decode(), base64.b64encode(body).decode(), str(expected))
    value = json.loads(result.stdout or "{}")
    if not isinstance(value, dict):
        raise AssertionError(f"{path} did not return an object")
    return value


def start(image: str, container: str, volume: str) -> None:
    run(
        "docker", "run", "--detach", "--name", container, "--network", "none",
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m", "--volume", f"{volume}:/var/lib/piphi/aqara",
        "--env", f"PIPHI_INTEGRATION_INTERNAL_TOKEN={INTERNAL_TOKEN}",
        "--env", f"PIPHI_AQARA_FAKE_API={SCENARIO}",
        "--env", "PIPHI_AQARA_APP_ID=fixture-client", "--env", "PIPHI_AQARA_APP_KEY=fixture-secret",
        "--env", "PIPHI_AQARA_KEY_ID=fixture-key", "--env", "PIPHI_AQARA_REDIRECT_URI=http://fixture.invalid/oauth/callback",
        image,
    )


def wait(container: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            request_json(container, "/health"); return
        except subprocess.CalledProcessError:
            time.sleep(0.25)
    logs = run("docker", "logs", container, check=False)
    raise AssertionError(logs.stdout + logs.stderr)


def protected_routes_fail_closed(container: str) -> None:
    for path in ("/state", "/entities", "/events", "/diagnostics", "/ui-config", "/docs", "/openapi.json"):
        request_json(container, path, expected=401)
    request_json(container, "/config", method="POST", payload={}, expected=401)
    request_json(container, "/command", method="POST", payload={}, expected=401)


def configure(container: str, headers: dict[str, str]) -> str:
    started = request_json(container, "/oauth/start", method="POST", headers=headers, payload={"region": "us"})
    state = parse_qs(urlparse(started["authorization_url"]).query)["state"][0]
    callback = request_json(container, f"/oauth/callback?state={state}&code=fixture-code")
    request_json(container, "/config", method="POST", headers=headers, payload={"id": CONFIG_ID, "oauth_session": callback["oauth_session"], "did": "fixture-device-1"})
    entities = request_json(container, "/entities", headers=headers)["entities"]
    if len(entities) != 1 or not entities[0]["id"].startswith("aqara-device-"):
        raise AssertionError(f"stable identity missing: {entities}")
    if [item["id"] for item in entities[0]["available_commands"]] != ["refresh"]:
        raise AssertionError("release must expose no consequential controls")
    return entities[0]["id"]


def assert_runtime(container: str, headers: dict[str, str], *, configure_account: bool) -> None:
    protected_routes_fail_closed(container)
    entity_id = configure(container, headers) if configure_account else request_json(container, "/entities", headers=headers)["entities"][0]["id"]
    rendered = json.dumps(request_json(container, "/state", headers=headers), sort_keys=True)
    for canary in ("fixture-secret", "fixture-access-token", "fixture-refresh-token", "fixture-open-id"):
        if canary in rendered:
            raise AssertionError(f"sensitive canary crossed state: {canary}")
    action_headers = {**headers, "X-PiPhi-Idempotency-Key": "aqara-qualification-refresh-1"}
    request_json(container, "/command", method="POST", headers=action_headers, payload={"command": "refresh", "config_id": CONFIG_ID, "entity_id": entity_id, "args": {}})
    replay = request_json(container, "/command", method="POST", headers=action_headers, payload={"command": "refresh", "config_id": CONFIG_ID, "entity_id": entity_id, "args": {}})
    if replay.get("replayed") is not True:
        raise AssertionError("refresh idempotency was not durable")


def qualify(args: argparse.Namespace) -> dict[str, Any]:
    inspect_image(args.image, args)
    suffix = f"{os.getpid()}-{int(time.time())}"; container = f"piphi-aqara-qualification-{suffix}"; volume = f"piphi-aqara-data-{suffix}"
    headers = dict(build_runtime_auth_headers(container_id=CONTAINER_ID, internal_token=INTERNAL_TOKEN))
    run("docker", "volume", "create", volume)
    try:
        start(args.image, container, volume); wait(container); assert_runtime(container, headers, configure_account=True)
        run("docker", "rm", "--force", container)
        start(args.image, container, volume); wait(container); assert_runtime(container, headers, configure_account=False)
        return {"status": "passed", "image": args.image, "network": "none", "read_only_rootfs": True, "simulator": SCENARIO, "live_account_qualification": False, "restart_persistence": True}
    finally:
        run("docker", "rm", "--force", container, check=False); run("docker", "volume", "rm", "--force", volume, check=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(); parser.add_argument("--image", required=True); parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True); parser.add_argument("--manifest-sha256", required=True); parser.add_argument("--behaviors-sha256", required=True)
    print(json.dumps(qualify(parser.parse_args()), sort_keys=True))
