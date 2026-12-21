#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from piphi_runtime_kit_python import build_runtime_auth_headers

CONFIG_ID = "aqara-release-qualification"
CONTAINER_ID = "aqara-release-container"
INTERNAL_TOKEN = "aqara-release-runtime-token"
REPLACEMENT_TOKEN = "replacement-aqara-runtime-token"
SCENARIO = "release-qualification-v1"
STATE_DIR = "/var/lib/piphi/aqara"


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
import base64,json,os,sys
from urllib.error import HTTPError
from urllib.request import Request,urlopen
method,path,headers64,payload64,expected=sys.argv[1:]
url=f"http://127.0.0.1:{os.environ['PORT']}{path}"
headers=json.loads(base64.b64decode(headers64)); body=base64.b64decode(payload64) if payload64 else None
request=Request(url,data=body,headers=headers,method=method)
try: response=urlopen(request,timeout=5); status=response.status; content=response.read()
except HTTPError as exc: status=exc.code; content=exc.read()
if status != int(expected): raise SystemExit(f"status={status} expected={expected}")
print(content.decode() or '{}')
'''


def request_json(container: str, path: str, *, method: str = "GET", headers: dict[str, str] | None = None, payload: dict[str, Any] | None = None, expected: int = 200) -> dict[str, Any]:
    request_headers = {"Accept": "application/json", **(headers or {})}
    body = b"" if payload is None else json.dumps(payload).encode()
    if body:
        request_headers["Content-Type"] = "application/json"
    result = run(
        "docker", "exec", container, "python", "-c", _REQUEST, method, path,
        base64.b64encode(json.dumps(request_headers).encode()).decode(),
        base64.b64encode(body).decode(), str(expected), check=False,
    )
    if result.returncode:
        raise AssertionError(f"{method} {path.split('?')[0]} failed: {result.stderr.strip()}")
    secrets = (INTERNAL_TOKEN, REPLACEMENT_TOKEN, "fixture-secret", "fixture-access-token", "fixture-refresh-token")
    # Discovery supplies open_id as part of the manifest's required identity.
    if path != "/discover":
        secrets += ("fixture-open-id",)
    if any(secret in result.stdout for secret in secrets):
        raise AssertionError("sensitive canary crossed runtime API")
    value = json.loads(result.stdout or "{}")
    if not isinstance(value, dict):
        raise AssertionError(f"{path} did not return an object")
    return value


def start(image: str, container: str, volume: str, *, injected: bool = False, replacement: bool = False) -> None:
    oauth = [] if replacement or not injected else [
        "--env", "PIPHI_AQARA_APP_ID=fixture-client", "--env", "PIPHI_AQARA_APP_KEY=fixture-secret",
        "--env", "PIPHI_AQARA_KEY_ID=fixture-key", "--env", "PIPHI_AQARA_REDIRECT_URI=https://fixture.invalid/oauth/callback",
    ]
    mount = [
        "--mount", f"type=bind,src={Path(__file__).resolve().parents[1] / 'tests/fake_api.py'},dst=/app/fake_api.py,readonly",
    ] if injected else []
    command = ["python", "-c", "from fake_api import run_with_injected_peer; run_with_injected_peer()"] if injected else []
    run(
        "docker", "run", "--detach", "--name", container, "--network", "none",
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m", "--volume", f"{volume}:{STATE_DIR}",
        "--health-interval", "2s", "--env", f"PORT={43672 if replacement else 43671}",
        "--env", "PIPHI_RUNTIME_MODE=managed", "--env", "PIPHI_RUNTIME_NETWORK_MODE=host",
        "--env", f"PIPHI_CONTAINER_ID={CONTAINER_ID}",
        "--env", f"PIPHI_INTEGRATION_INTERNAL_TOKEN={REPLACEMENT_TOKEN if replacement else INTERNAL_TOKEN}",
        *mount, *oauth, image, *command,
    )


def wait(container: str, volume: str) -> str:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        info = json.loads(run("docker", "inspect", container).stdout)[0]
        if not info["State"]["Running"]:
            break
        if info["State"]["Health"]["Status"] == "healthy":
            mounts = [m for m in info["Mounts"] if m["Destination"] == STATE_DIR]
            if len(mounts) != 1 or mounts[0]["Type"] != "volume" or not mounts[0]["RW"] or mounts[0]["Name"] != volume:
                raise AssertionError("wrong writable Aqara volume")
            health = request_json(container, "/health")
            if (health["status"], health["integration"]["id"], health["runtime"]["container_id"]) != (
                "ok", "aqara-open-api", CONTAINER_ID,
            ):
                raise AssertionError("unhealthy or mismatched runtime")
            return mounts[0]["Name"]
        time.sleep(0.5)
    raise AssertionError("Aqara image did not become healthy on the allocated port")


def protected_routes_fail_closed(container: str) -> None:
    for path in ("/state", "/entities", "/events", "/diagnostics", "/ui-config", "/docs", "/openapi.json"):
        request_json(container, path, expected=401)
    for path in ("/discover", "/config", "/command", "/configs/sync", "/deconfigure"):
        request_json(container, path, method="POST", payload={}, expected=401)


def configure(container: str, headers: dict[str, str]) -> str:
    request_json(container, "/configs/sync", method="POST", headers=headers, payload={
        "container_id": CONTAINER_ID, "integration_id": "aqara-open-api", "generation": 1, "configs": [],
    })
    discovery = request_json(container, "/discover", method="POST", headers=headers, payload={"inputs": {
        "region": "us", "app_id": "fixture-client", "app_key": "fixture-secret", "key_id": "fixture-key",
        "access_token": "fixture-access-token", "open_id": "fixture-open-id",
    }})
    if discovery["devices"][0]["did"] != "fixture-device-1" or discovery["devices"][0]["open_id"] != "fixture-open-id":
        raise AssertionError("fixture discovery failed")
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


_CHECK_STORAGE = """
import json, os, stat, sys
from pathlib import Path
root = Path(sys.argv[1])
assert (os.geteuid(), os.getegid()) == (10001, 10001)
assert os.access(root, os.W_OK)
listeners = [row.split()[1] for row in Path("/proc/net/tcp").read_text().splitlines()[1:] if row.split()[3] == "0A"]
assert listeners == [f"0100007F:{int(os.environ['PORT']):04X}"], listeners
store = root / "configs.json"
for path in (store, root / "automation-actions.sqlite3"):
    info = path.stat()
    assert (info.st_uid, info.st_gid) == (10001, 10001) and info.st_size > 0
assert stat.S_IMODE(store.stat().st_mode) == 0o600
config = json.loads(store.read_text())["configs"][sys.argv[2]]
assert config["app_key"] == "fixture-secret" and config["open_id"] == "fixture-open-id"
assert config["access_token"] == "fixture-access-token" and config["refresh_token"] == "fixture-refresh-token"
assert not config.get("auth_code") and not config.get("oauth_session")
assert os.environ["PIPHI_INTEGRATION_INTERNAL_TOKEN"] not in store.read_text()
"""


def assert_runtime(container: str, headers: dict[str, str], *, previous_id: str | None = None) -> str:
    protected_routes_fail_closed(container)
    request_json(container, "/config", method="POST", headers=headers, payload={"app_key": "fixture-secret"}, expected=422)
    entity_id = previous_id or configure(container, headers)
    if [e["id"] for e in request_json(container, "/entities", headers=headers)["entities"]] != [entity_id]:
        raise AssertionError("entity identity changed across replacement")
    for path in ("/state?refresh=true&refresh_request_id=qualification", "/events", "/diagnostics", "/ui-config"):
        request_json(container, path, headers=headers)
    action_headers = {**headers, "X-PiPhi-Idempotency-Key": "aqara-qualification-refresh-1"}
    result = request_json(container, "/command", method="POST", headers=action_headers, payload={"command": "refresh", "config_id": CONFIG_ID, "entity_id": entity_id, "args": {}})
    if result.get("replayed") is not (previous_id is not None):
        raise AssertionError("refresh idempotency was not durable")
    run("docker", "exec", container, "python", "-c", _CHECK_STORAGE, STATE_DIR, CONFIG_ID)
    return entity_id


def qualify(args: argparse.Namespace) -> dict[str, Any]:
    inspect_image(args.image, args)
    suffix = uuid.uuid4().hex
    container = f"piphi-aqara-qualification-{suffix}"
    volume = f"piphi-aqara-data-{suffix}"
    headers = dict(build_runtime_auth_headers(container_id=CONTAINER_ID, internal_token=INTERNAL_TOKEN))
    run("docker", "volume", "create", volume)
    try:
        start(args.image, container, volume)
        wait(container, volume)
        protected_routes_fail_closed(container)
        run("docker", "rm", "--force", container)
        start(args.image, container, volume, injected=True)
        predecessor = wait(container, volume)
        entity_id = assert_runtime(container, headers)
        run("docker", "rm", "--force", container)
        start(args.image, container, predecessor, injected=True, replacement=True)
        wait(container, predecessor)
        request_json(container, "/entities", headers=headers, expected=401)
        headers = dict(build_runtime_auth_headers(container_id=CONTAINER_ID, internal_token=REPLACEMENT_TOKEN))
        assert_runtime(container, headers, previous_id=entity_id)
        request_json(container, "/deconfigure", method="POST", headers=headers, payload={"config": {"config_id": CONFIG_ID}})
        if request_json(container, "/entities", headers=headers)["entities"]:
            raise AssertionError("deconfigured entity still present")
        return {
            "status": "passed", "image": args.image, "network": "none", "read_only_rootfs": True,
            "simulator": SCENARIO, "live_account_qualification": False, "restart_persistence": True,
            "default_command_startup": True, "restart_peer": "injected",
            "managed_loopback": True, "credential_restore": True, "ledger_replay": True,
            "writable_identity": "10001:10001",
        }
    finally:
        run("docker", "rm", "--force", container, check=False)
        run("docker", "volume", "rm", "--force", volume, check=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(); parser.add_argument("--image", required=True); parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True); parser.add_argument("--manifest-sha256", required=True); parser.add_argument("--behaviors-sha256", required=True)
    print(json.dumps(qualify(parser.parse_args()), sort_keys=True))
