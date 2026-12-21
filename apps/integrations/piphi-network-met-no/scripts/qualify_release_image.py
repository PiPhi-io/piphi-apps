#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
import time
import uuid
from pathlib import Path


def command(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, check=check, text=True, capture_output=True)


def qualify_storage(image: str, name: str, volume: str) -> str:
    scripts = Path(__file__).resolve().parent
    container = json.loads((scripts.parent / "manifest.json").read_text(encoding="utf-8"))["runtime"]["linux"]["container"]
    mount, = container["volumes"]
    destination = mount["container"]
    fixture = scripts.parent / "tests" / "fixtures" / "locationforecast-complete.json"
    source = volume
    for phase in ("fresh", "replacement"):
        command(
            "docker", "run", "--pull=never", "--name", name, "--network=none", "--read-only", "--cap-drop=ALL",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
            "-e", "PIPHI_INTEGRATION_INTERNAL_TOKEN=qualification",
            "-e", "PIPHI_CONTAINER_ID=qualification",
            *(arg for key, value in container["environment"].items() for arg in ("-e", f"{key}={value}")),
            "--mount", f"type=volume,src={source},dst={destination}",
            "--mount", f"type=bind,src={scripts / 'container_state_probe.py'},dst=/qualification/probe.py,readonly",
            "--mount", f"type=bind,src={fixture},dst=/qualification/locationforecast.json,readonly",
            "--entrypoint", "python", image, "/qualification/probe.py",
            "/qualification/locationforecast.json", f"{destination}/qualification-evidence.json", phase,
        )
        mounts = json.loads(command("docker", "inspect", name).stdout)[0]["Mounts"]
        previous, = [item for item in mounts if item["Destination"] == destination]
        assert previous["Type"] == "volume" and previous["RW"] and previous["Name"] == volume
        source = previous["Name"]
        command("docker", "rm", name)
    return source


def qualify(image: str, version: str, revision: str, soak_seconds: int) -> None:
    inspected = json.loads(command("docker", "image", "inspect", image).stdout)[0]
    config = inspected["Config"]
    assert config["User"] == "piphi"
    assert config["Labels"]["org.opencontainers.image.version"] == version
    assert config["Labels"]["org.opencontainers.image.revision"] == revision
    assert not config.get("Volumes")
    assert config.get("Healthcheck")
    name = f"piphi-met-no-qualify-{uuid.uuid4().hex[:8]}"
    scripts = Path(__file__).resolve().parent
    container = json.loads((scripts.parent / "manifest.json").read_text(encoding="utf-8"))["runtime"]["linux"]["container"]
    mount, = container["volumes"]
    volume = f"{mount['host']}-qualification-{uuid.uuid4().hex}"
    destination = mount["container"]
    command("docker", "volume", "create", volume)
    try:
        previous = qualify_storage(image, name, volume)
        evidence = json.loads(command(
            "docker", "run", "--rm", "--network=none",
            "--mount", f"type=volume,src={volume},dst=/var/lib/piphi/met-no,readonly",
            "--entrypoint", "cat", image, "/var/lib/piphi/met-no/qualification-evidence.json",
        ).stdout)
        assert evidence["network_mode"] == "none"
        assert evidence["failure"] == {"connected": False, "data_stale": True, "reason": "server_error", "status": 503}
        assert evidence["recovery"] == {"connected": True, "data_stale": False}
        command("docker", "run", "--detach", "--network=none", "--name", name, "--read-only", "--cap-drop=ALL", "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m", "--mount", f"type=volume,src={previous},dst={destination}", "-e", "PIPHI_INTEGRATION_INTERNAL_TOKEN=qualification", "-e", "PIPHI_CONTAINER_ID=qualification", image)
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
        unauthorized = command(
            "docker", "exec", name, "python", "-c",
            "import urllib.error,urllib.request;\ntry: urllib.request.urlopen('http://127.0.0.1:8090/state')\nexcept urllib.error.HTTPError as e: print(e.code)",
        ).stdout.strip()
        assert unauthorized == "401"
        authenticated = json.loads(command(
            "docker", "exec", name, "python", "-c",
            "import json,urllib.request;r=urllib.request.Request('http://127.0.0.1:8090/state',headers={'X-PiPhi-Integration-Token':'qualification','X-Container-Id':'qualification'});print(json.dumps(json.load(urllib.request.urlopen(r))))",
        ).stdout)
        restored = authenticated["entries"]["qualification-home"]["latest_state"]
        assert restored["connected"] is False and restored["data_stale"] is True
        assert restored["stale_reason"] == "restored_last_good"
        soak_deadline = time.monotonic() + soak_seconds
        while time.monotonic() < soak_deadline:
            assert command("docker", "inspect", "--format", "{{.State.Running}} {{.State.Health.Status}}", name).stdout.strip() == "true healthy"
            time.sleep(min(5, max(0.1, soak_deadline - time.monotonic())))
    finally:
        command("docker", "rm", "--force", name, check=False)
        command("docker", "volume", "rm", volume, check=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True); parser.add_argument("--version", required=True); parser.add_argument("--revision", required=True)
    parser.add_argument("--soak-seconds", type=int, default=65)
    args = parser.parse_args(); qualify(args.image, args.version, args.revision, args.soak_seconds)
    print("Exact non-root, read-only, auth, restart-stale, recovery, and soak contract verified.")
