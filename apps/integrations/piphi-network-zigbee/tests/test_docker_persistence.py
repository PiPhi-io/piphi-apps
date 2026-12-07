from __future__ import annotations

import os
import subprocess
from uuid import uuid4

import pytest


def test_fresh_oci_volume_allows_private_config_save_and_reload_as_runtime_uid() -> None:
    image = os.getenv("PIPHI_ZIGBEE_TEST_IMAGE")
    if not image:
        pytest.skip("Set PIPHI_ZIGBEE_TEST_IMAGE to opt into an isolated Docker persistence check.")
    docker = os.getenv("PIPHI_ZIGBEE_TEST_DOCKER", "docker")
    context = os.getenv("PIPHI_ZIGBEE_TEST_DOCKER_CONTEXT", "desktop-linux")
    command = [docker, "--context", context]
    volume = f"piphi-zigbee-persistence-test-{uuid4().hex}"

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*command, *args], capture_output=True, text=True, timeout=120, check=False
        )

    created = run("volume", "create", volume)
    assert created.returncode == 0, created.stdout + created.stderr
    try:
        script = """
import os
from piphi_network_zigbee.persistence import load_entries, save_entries, state_path

assert os.getuid() == os.getgid() == 10001
entries = {"fixture": {"config_id": "fixture", "mqtt_topic": "zigbee2mqtt/fixture"}}
save_entries(entries)
assert load_entries() == entries
assert state_path().stat().st_mode & 0o777 == 0o600
directory = state_path().parent.stat()
assert directory.st_uid == directory.st_gid == 10001
assert directory.st_mode & 0o777 == 0o700
print("private persistence save/reload succeeded as 10001:10001")
"""
        result = run(
            "run",
            "--rm",
            "--pull=never",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--mount",
            f"type=volume,source={volume},target=/var/lib/piphi",
            "--entrypoint",
            "python",
            image,
            "-c",
            script,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        removed = run("volume", "rm", volume)
        assert removed.returncode == 0, removed.stdout + removed.stderr
