#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
import time
import uuid


def command(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, check=check, text=True, capture_output=True)


def qualify(image: str, version: str, revision: str) -> None:
    inspected = json.loads(command("docker", "image", "inspect", image).stdout)[0]
    config = inspected["Config"]
    assert config["User"] == "piphi"
    assert config["Labels"]["org.opencontainers.image.version"] == version
    assert config["Labels"]["org.opencontainers.image.revision"] == revision
    assert "/var/lib/piphi/met-no" in config["Volumes"]
    assert config.get("Healthcheck")
    name = f"piphi-met-no-qualify-{uuid.uuid4().hex[:8]}"
    volume = f"piphi-met-no-state-{uuid.uuid4().hex[:8]}"
    command("docker", "volume", "create", volume)
    try:
        command("docker", "run", "--detach", "--name", name, "--read-only", "--cap-drop=ALL", "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m", "--mount", f"type=volume,src={volume},dst=/var/lib/piphi/met-no", "-e", "PIPHI_INTEGRATION_INTERNAL_TOKEN=qualification", image)
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            status = command("docker", "inspect", "--format", "{{.State.Health.Status}}", name).stdout.strip()
            if status == "healthy":
                break
            if status == "unhealthy":
                raise AssertionError("container healthcheck became unhealthy")
            time.sleep(1)
        else:
            raise AssertionError("container healthcheck did not become healthy")
        assert command("docker", "exec", name, "sh", "-c", "touch /app/must-fail", check=False).returncode != 0
        command("docker", "exec", name, "sh", "-c", "touch /var/lib/piphi/met-no/writable")
        assert command("docker", "inspect", "--format", "{{.HostConfig.ReadonlyRootfs}} {{json .HostConfig.CapDrop}}", name).stdout.strip() == "true [\"ALL\"]"
    finally:
        command("docker", "rm", "--force", name, check=False)
        command("docker", "volume", "rm", volume, check=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True); parser.add_argument("--version", required=True); parser.add_argument("--revision", required=True)
    args = parser.parse_args(); qualify(args.image, args.version, args.revision)
    print("Exact non-root, read-only, capability-dropped container contract verified.")
