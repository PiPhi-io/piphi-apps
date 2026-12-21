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

TOKEN = "octopus-release-runtime-token"
CONFIG_ID = "octopus-release-qualification"
CONTAINER_ID = "octopus-isolated-test"
INSTALLED_ID = "eca9b3b4-1954-4c3f-a980-232335235231"


def run(*command: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, check=check, text=True, capture_output=True)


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


def request_json(container: str, path: str, *, method: str = "GET", authenticated: bool = True, payload: dict[str, Any] | None = None, expected: int = 200) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    if authenticated:
        headers["X-PiPhi-Integration-Token"] = TOKEN
        headers["X-Container-Id"] = CONTAINER_ID
    body = b"" if payload is None else json.dumps(payload).encode()
    if body:
        headers["Content-Type"] = "application/json"
    result = run("docker", "exec", container, "python", "-c", _REQUEST, method, f"http://127.0.0.1:4212{path}", base64.b64encode(json.dumps(headers).encode()).decode(), base64.b64encode(body).decode(), str(expected))
    return json.loads(result.stdout or "{}")


def inspect_image(image: str, args: argparse.Namespace) -> None:
    if "@sha256:" in image:
        run("docker", "pull", image)
    config = json.loads(run("docker", "image", "inspect", image).stdout)[0].get("Config") or {}
    if config.get("User") != "piphi" or not config.get("Healthcheck"):
        raise AssertionError("release image must be non-root and healthchecked")
    expected = {"org.opencontainers.image.version": args.version, "org.opencontainers.image.revision": args.revision, "io.piphi.manifest.sha256": args.manifest_sha256, "io.piphi.behaviors.sha256": args.behaviors_sha256}
    for key, value in expected.items():
        if (config.get("Labels") or {}).get(key) != value:
            raise AssertionError(f"{key} mismatch")


def start(image: str, container: str, volume: str, *, peer: bool = False) -> None:
    command = ["python", "-c", Path(__file__).with_name("qualification_peer.py").read_text()] if peer else []
    run("docker", "run", "--detach", "--name", container, "--network", "none",
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m", "--volume", f"{volume}:/var/lib/piphi/octopus",
        "--env", f"PIPHI_INTEGRATION_INTERNAL_TOKEN={TOKEN}",
        "--env", f"PIPHI_INTEGRATION_ID={INSTALLED_ID}",
        "--env", f"PIPHI_CONTAINER_ID={CONTAINER_ID}", image, *command)


def wait(container: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            request_json(container, "/health", authenticated=False); return
        except subprocess.CalledProcessError:
            time.sleep(0.25)
    logs = run("docker", "logs", container, check=False)
    raise AssertionError(logs.stdout + logs.stderr)


def assert_auth(container: str) -> None:
    for path in ("/state", "/entities", "/events", "/diagnostics", "/ui-config", "/docs", "/openapi.json"):
        request_json(container, path, authenticated=False, expected=401)
    request_json(container, "/config", method="POST", authenticated=False, payload={}, expected=401)
    request_json(container, "/command", method="POST", authenticated=False, payload={}, expected=401)


def assert_runtime(container: str, *, configure: bool) -> str:
    if configure:
        request_json(container, "/config", method="POST", payload={"id": CONFIG_ID, "product_code": "AGILE-FLEX-22-11-25", "tariff_code": "E-1R-AGILE-FLEX-22-11-25-A"})
    entities = request_json(container, "/entities")["entities"]
    if len(entities) != 1 or [item["id"] for item in entities[0]["available_commands"]] != ["refresh"]:
        raise AssertionError("exact read-only entity contract missing")
    payload = request_json(container, "/state")
    state = payload["entries"][CONFIG_ID]["latest_state"]
    if (state["current_rate"], state["next_rate"]) != (12.5, 18.25) or "api_key" in json.dumps(payload):
        raise AssertionError("last-good tariff state missing or sensitive scope leaked")
    if state["connected"] != configure or state["data_stale"] == configure:
        raise AssertionError("unexpected tariff freshness")
    return state["fetched_at"]


def qualify(args: argparse.Namespace) -> dict[str, Any]:
    inspect_image(args.image, args)
    suffix = f"{os.getpid()}-{int(time.time())}"; container = f"piphi-octopus-qualification-{suffix}"; volume = f"piphi-octopus-data-{suffix}"
    clean = volume + "-clean"
    run("docker", "volume", "create", clean)
    try:
        start(args.image, container, clean)
        wait(container)
        assert_auth(container)
        if request_json(container, "/state")["entries"] or request_json(container, "/entities")["entities"]:
            raise AssertionError("unconfigured image reported tariff data")
    finally:
        run("docker", "rm", "--force", container, check=False)
        run("docker", "volume", "rm", "--force", clean, check=False)

    run("docker", "volume", "create", volume)
    try:
        start(args.image, container, volume, peer=True)
        wait(container)
        assert_auth(container)
        fetched = assert_runtime(container, configure=True)
        run("docker", "rm", "--force", container)
        start(args.image, container, volume, peer=True)
        wait(container)
        if assert_runtime(container, configure=False) != fetched:
            raise AssertionError("restart did not preserve the original fetch")
        assert_auth(container)
        return {"status": "passed", "image": args.image, "network": "none", "read_only_rootfs": True,
                "live_account_qualification": False, "live_provider_qualification": False,
                "untouched_image": {"health": True, "authentication": True, "empty_state": True},
                "injected_http_peer": {"config": True, "entities": True, "rates": True, "restart_persistence": True}}
    finally:
        run("docker", "rm", "--force", container, check=False); run("docker", "volume", "rm", "--force", volume, check=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(); parser.add_argument("--image", required=True); parser.add_argument("--version", required=True); parser.add_argument("--revision", required=True); parser.add_argument("--manifest-sha256", required=True); parser.add_argument("--behaviors-sha256", required=True)
    print(json.dumps(qualify(parser.parse_args()), sort_keys=True))
