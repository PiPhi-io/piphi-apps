#!/usr/bin/env python3
from __future__ import annotations

import argparse
import http.client
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import uuid
from typing import Any

FAKE_UPSD = r'''
import socketserver
from pathlib import Path

control = Path("/control")

class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        if (control / "offline").exists():
            return
        while line := self.rfile.readline():
            command = line.decode("ascii").strip()
            with (control / "commands.log").open("a") as log:
                log.write(command + "\n")
            if command == "LIST UPS":
                response = 'BEGIN LIST UPS\nUPS exact "Exact image fixture"\nEND LIST UPS\n'
            elif command == "LIST VAR exact":
                response = ('BEGIN LIST VAR exact\nVAR exact ups.status "OL"\n'
                            'VAR exact battery.charge "91"\nVAR exact battery.runtime "900"\n'
                            'VAR exact ups.load "24"\nEND LIST VAR exact\n')
            else:
                response = "ERR UNKNOWN-COMMAND\n"
            self.wfile.write(response.encode("ascii"))
            self.wfile.flush()

with Server(("0.0.0.0", 3493), Handler) as server:
    server.serve_forever()
'''


def run(*command: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, check=check, text=True, capture_output=True)


def request(port: int, method: str, path: str, *, headers: dict[str, str] | None = None, payload: Any = None) -> tuple[int, Any]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    body = None if payload is None else json.dumps(payload)
    actual_headers = dict(headers or {})
    if body is not None:
        actual_headers["content-type"] = "application/json"
    try:
        connection.request(method, path, body=body, headers=actual_headers)
        response = connection.getresponse()
        raw = response.read()
        value = json.loads(raw) if raw else None
        return response.status, value
    finally:
        connection.close()


def wait_for(predicate, *, timeout: float, description: str) -> Any:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        try:
            last = predicate()
            if last:
                return last
        except (ConnectionError, OSError, ValueError):
            pass
        time.sleep(0.25)
    raise AssertionError(f"timed out waiting for {description}: {last!r}")


def validate_image_metadata(args: argparse.Namespace) -> None:
    if "@sha256:" in args.image:
        run("docker", "pull", args.image)
    inspected = json.loads(run("docker", "image", "inspect", args.image).stdout)[0]
    config = inspected.get("Config") or {}
    if config.get("User") not in {"65532", "65532:65532"}:
        raise AssertionError("release image must run as UID 65532")
    labels = config.get("Labels") or {}
    expected = {
        "org.opencontainers.image.version": args.version,
        "org.opencontainers.image.revision": args.revision,
        "io.piphi.manifest.sha256": args.manifest_sha256,
        "io.piphi.behaviors.sha256": args.behaviors_sha256,
    }
    for name, value in expected.items():
        if labels.get(name) != value:
            raise AssertionError(f"release image label {name} does not match")


def qualify_storage(image: str) -> None:
    root = Path(__file__).resolve().parents[1]
    container = json.loads((root / "manifest.json").read_text(encoding="utf-8"))["runtime"]["linux"]["container"]
    mount, = container["volumes"]
    destination = mount["container"]
    name = f"nut-replay-{uuid.uuid4().hex}"
    volume = f"{mount['host']}-{name}"
    source = volume
    run("docker", "volume", "create", volume)
    try:
        for phase in ("fresh", "replacement"):
            run(
                "docker", "run", "--pull=never", "--name", name, "--network=none", "--read-only", "--cap-drop=ALL",
                "--mount", f"type=volume,src={source},dst={destination}",
                "--mount", f"type=bind,src={root / 'scripts/container_state_probe.py'},dst=/qualification/probe.py,readonly",
                "--mount", f"type=bind,src={root / 'tests/fixtures/upsd/snmp-ups-multi.json'},dst=/qualification/ups.json,readonly",
                "-e", f"PIPHI_NUT_STATE_PATH={container['environment']['PIPHI_NUT_STATE_PATH']}",
                "-e", "PIPHI_CONTAINER_ID=nut-release", "-e", "PIPHI_INTEGRATION_INTERNAL_TOKEN=qualification-token",
                "--entrypoint", "python", image, "/qualification/probe.py", phase,
            )
            mounts = json.loads(run("docker", "inspect", name).stdout)[0]["Mounts"]
            previous, = [item for item in mounts if item["Destination"] == destination]
            assert previous["Type"] == "volume" and previous["RW"] and previous["Name"] == volume
            source = previous["Name"]
            run("docker", "rm", name)
    finally:
        run("docker", "rm", "--force", name, check=False)
        run("docker", "volume", "rm", volume, check=False)


def qualify(args: argparse.Namespace) -> dict[str, Any]:
    validate_image_metadata(args)
    qualify_storage(args.image)
    name = f"nut-release-{uuid.uuid4().hex}"
    helper = f"nut-upsd-{os.getpid()}"
    network = f"nut-qualification-{os.getpid()}"
    temporary = tempfile.TemporaryDirectory(prefix="nut-qualification-")
    control = Path(temporary.name)
    control.chmod(0o777)
    fake_script = control / "fake_upsd.py"
    fake_script.write_text(FAKE_UPSD)
    fake_script.chmod(0o644)
    run("docker", "network", "create", network)
    run(
        "docker", "run", "--detach", "--name", helper, "--network", network,
        "--network-alias", "fake-ups", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--user", "65532:65532",
        "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=8m",
        "--mount", f"type=bind,src={fake_script},dst=/fake_upsd.py,readonly",
        "--mount", f"type=bind,src={control},dst=/control",
        "python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016",
        "python", "/fake_upsd.py",
    )
    wait_for(
        lambda: run("docker", "exec", helper, "python", "-c", "import socket;s=socket.create_connection(('127.0.0.1',3493),1);s.close()", check=False).returncode == 0,
        timeout=15,
        description="fake upsd helper",
    )
    run(
        "docker", "run", "--detach", "--name", name,
        "--network", network,
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16m",
        "--mount", f"type=volume,src={name}-data,dst=/data",
        "--env", "PIPHI_NUT_STATE_PATH=/data/nut-state.json",
        "--env", "PIPHI_CONTAINER_ID=nut-release", "--env", "PIPHI_INTEGRATION_INTERNAL_TOKEN=qualification-token",
        "--publish", "127.0.0.1::8090", args.image,
    )
    auth = {"x-container-id": "nut-release", "x-piphi-integration-token": "qualification-token"}
    try:
        inspected = json.loads(run("docker", "inspect", name).stdout)[0]
        host_port = int(inspected["NetworkSettings"]["Ports"]["8090/tcp"][0]["HostPort"])
        wait_for(lambda: request(host_port, "GET", "/health")[0] == 200, timeout=30, description="healthy runtime")
        if request(host_port, "GET", "/diagnostics")[0] != 401:
            raise AssertionError("diagnostics did not fail closed")
        if request(host_port, "GET", "/diagnostics", headers={**auth, "x-piphi-integration-token": "wrong"})[0] != 401:
            raise AssertionError("unconfigured runtime accepted an invalid token")
        payload = {
            "id": "exact-image", "config_id": "exact-image", "device_id": "exact-image",
            "container_id": "nut-release", "integration_id": "piphi-network-nut",
            "host": "fake-ups", "port": 3493, "tls_policy": "disabled",
            "poll_interval_seconds": 5, "stale_after_seconds": 15,
        }
        status, value = request(host_port, "POST", "/config", headers=auth, payload=payload)
        if status != 200:
            helper_logs = run("docker", "logs", helper, check=False).stderr
            runtime_logs = run("docker", "logs", name, check=False).stderr
            filesystem = run("docker", "exec", name, "sh", "-c", "id; ls -ld /data; touch /data/debug && ls -l /data", check=False)
            command_log = (control / "commands.log").read_text() if (control / "commands.log").exists() else ""
            raise AssertionError(f"exact image configuration failed: {status} {value}; helper={helper_logs!r}; runtime={runtime_logs!r}; filesystem={filesystem.stdout!r}/{filesystem.stderr!r}; commands={command_log!r}")
        if request(host_port, "GET", "/diagnostics", headers={**auth, "x-piphi-integration-token": "wrong"})[0] != 401:
            raise AssertionError("configured runtime accepted an invalid token")
        status, entities = request(host_port, "GET", "/entities", headers=auth)
        if status != 200 or len(entities.get("entities", [])) != 1 or entities["entities"][0]["available_commands"] != []:
            raise AssertionError("exact image did not expose one read-only UPS entity")
        command_status, _ = request(host_port, "POST", "/command", headers=auth, payload={"command": "INSTCMD", "params": {"name": "load.off"}})
        if command_status != 405:
            raise AssertionError("exact image accepted a mutating command")
        if run("docker", "exec", name, "sh", "-c", "test \"$(id -u)\" = 65532 && ! touch /rootfs-write && touch /data/state-write").returncode != 0:
            raise AssertionError("non-root/read-only runtime probe failed")

        (control / "offline").touch()
        wait_for(
            lambda: (
                (result := request(host_port, "GET", "/diagnostics", headers=auth))[0] == 200
                and bool(result[1].get("diagnostics", {}).get("poll_status", {}).get("exact-image", {}).get("stale"))
            ),
            timeout=25,
            description="stale state after upsd outage",
        )
        (control / "offline").unlink()
        wait_for(
            lambda: (
                (result := request(host_port, "GET", "/diagnostics", headers=auth))[0] == 200
                and result[1].get("diagnostics", {}).get("poll_status", {}).get("exact-image", {}).get("connected") is True
                and result[1].get("diagnostics", {}).get("poll_status", {}).get("exact-image", {}).get("stale") is False
            ),
            timeout=30,
            description="recovery after upsd restart",
        )
        forbidden = ("SET", "INSTCMD", "FSD", "LOGIN")
        commands = (control / "commands.log").read_text().splitlines()
        if any(command.startswith(forbidden) for command in commands):
            raise AssertionError("runtime sent a mutating upsd command")
        return {
            "status": "passed", "read_only_rootfs": True, "uid": 65532,
            "runtime_auth": "fail-closed", "stale_recovery": True, "upsd_commands": commands,
        }
    finally:
        run("docker", "rm", "--force", name, check=False)
        run("docker", "volume", "rm", f"{name}-data", check=False)
        run("docker", "rm", "--force", helper, check=False)
        run("docker", "network", "rm", network, check=False)
        temporary.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--behaviors-sha256", required=True)
    print(json.dumps(qualify(parser.parse_args()), sort_keys=True))
