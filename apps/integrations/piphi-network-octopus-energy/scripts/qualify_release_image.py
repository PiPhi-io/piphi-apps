#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import time
from typing import Any

TOKEN = "octopus-release-runtime-token"
CONFIG_ID = "octopus-release-qualification"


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


def start(image: str, container: str, volume: str) -> None:
    run("docker", "run", "--detach", "--name", container, "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m", "--volume", f"{volume}:/var/lib/piphi/octopus", "--env", f"PIPHI_INTEGRATION_INTERNAL_TOKEN={TOKEN}", "--env", "PIPHI_OCTOPUS_FAKE_API=release-qualification-v1", image)


def wait(container: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            request_json(container, "/health", authenticated=False); return
        except subprocess.CalledProcessError:
            time.sleep(0.25)
    logs = run("docker", "logs", container, check=False)
    raise AssertionError(logs.stdout + logs.stderr)


def assert_runtime(container: str, *, configure: bool) -> None:
    for path in ("/state", "/entities", "/events", "/diagnostics", "/ui-config", "/docs", "/openapi.json"):
        request_json(container, path, authenticated=False, expected=401)
    request_json(container, "/config", method="POST", authenticated=False, payload={}, expected=401)
    request_json(container, "/command", method="POST", authenticated=False, payload={}, expected=401)
    if configure:
        request_json(container, "/config", method="POST", payload={"id": CONFIG_ID, "product_code": "AGILE-FLEX-22-11-25", "tariff_code": "E-1R-AGILE-FLEX-22-11-25-A"})
    entities = request_json(container, "/entities")["entities"]
    if len(entities) != 1 or [item["id"] for item in entities[0]["available_commands"]] != ["refresh"]:
        raise AssertionError("exact read-only entity contract missing")
    rendered = json.dumps(request_json(container, "/state"), sort_keys=True)
    if "current_rate" not in rendered or "api_key" in rendered:
        raise AssertionError("last-good tariff state missing or sensitive scope leaked")


def qualify(args: argparse.Namespace) -> dict[str, Any]:
    inspect_image(args.image, args)
    suffix = f"{os.getpid()}-{int(time.time())}"; container = f"piphi-octopus-qualification-{suffix}"; volume = f"piphi-octopus-data-{suffix}"
    run("docker", "volume", "create", volume)
    try:
        start(args.image, container, volume); wait(container); assert_runtime(container, configure=True)
        run("docker", "rm", "--force", container)
        start(args.image, container, volume); wait(container); assert_runtime(container, configure=False)
        return {"status": "passed", "image": args.image, "network": "none", "read_only_rootfs": True, "live_account_qualification": False, "restart_persistence": True}
    finally:
        run("docker", "rm", "--force", container, check=False); run("docker", "volume", "rm", "--force", volume, check=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(); parser.add_argument("--image", required=True); parser.add_argument("--version", required=True); parser.add_argument("--revision", required=True); parser.add_argument("--manifest-sha256", required=True); parser.add_argument("--behaviors-sha256", required=True)
    print(json.dumps(qualify(parser.parse_args()), sort_keys=True))
