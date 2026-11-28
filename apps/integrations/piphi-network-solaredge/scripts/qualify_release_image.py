#!/usr/bin/env python3
"""Exercise an exact SolarEdge image under its read-only fail-closed profile."""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def run(*args: str, check: bool = True) -> str:
    return subprocess.run(args, check=check, text=True, capture_output=True).stdout


def status(url: str, *, method: str = "GET") -> int:
    request = Request(url, data=b"{}" if method == "POST" else None, method=method, headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=3) as response:
            return response.status
    except HTTPError as exc:
        return exc.code


def wait_healthy(base_url: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            if status(f"{base_url}/health") == 200:
                return
        except (URLError, TimeoutError, OSError):
            pass
        time.sleep(0.25)
    raise AssertionError("exact release image did not become healthy")


def qualify(image: str, port: int) -> dict[str, object]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))
    suffix = f"{os.getpid()}-{int(time.time())}"
    container = f"piphi-solaredge-qualification-{suffix}"
    volume = f"piphi-solaredge-qualification-{suffix}"
    run("docker", "volume", "create", volume)
    try:
        run(
            "docker", "run", "--detach", "--name", container,
            "--read-only", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16m",
            "--volume", f"{volume}:/var/lib/piphi",
            "--publish", f"127.0.0.1:{port}:8090", image,
        )
        base = f"http://127.0.0.1:{port}"
        wait_healthy(base)
        protected = {
            "GET": ("/diagnostics", "/entities", "/state", "/events", "/ui-config"),
            "POST": ("/discover", "/config", "/config/sync", "/command", "/oauth/start", "/oauth/revoke/missing"),
        }
        for method, paths in protected.items():
            for path in paths:
                if status(f"{base}{path}", method=method) != 401:
                    raise AssertionError(f"{method} {path} did not fail closed")
        inspect = json.loads(run("docker", "inspect", container))[0]
        if ((inspect.get("Config") or {}).get("User")) != "piphi":
            raise AssertionError("container does not run as piphi")
        if inspect.get("HostConfig", {}).get("ReadonlyRootfs") is not True:
            raise AssertionError("qualification did not enforce a read-only root filesystem")
        return {"status": "passed", "image": image, "read_only": True, "fail_closed_routes": 11}
    finally:
        run("docker", "rm", "--force", container, check=False)
        run("docker", "volume", "rm", "--force", volume, check=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="Exact name@sha256:digest")
    parser.add_argument("--port", type=int, default=38090)
    arguments = parser.parse_args()
    if "@sha256:" not in arguments.image:
        raise SystemExit("--image must be pinned by digest")
    print(json.dumps(qualify(arguments.image, arguments.port), sort_keys=True))
