"""Offline checks of the image lab's orchestration and injected runtime."""

import argparse
import json
import os
import subprocess
import sys

import pytest

from scripts import qualify_release_image as lab


@pytest.fixture(scope="module")
def image_evidence(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("tesla-image")
    # Fresh imports bypass conftest's injected factories and in-memory registry.
    root = lab.PEERS.parent
    env = {k: v for k, v in os.environ.items() if not k.startswith("PIPHI_")}
    env.update(
        PYTHONPATH=os.pathsep.join([str(root), str(root / "src")]),
        PIPHI_RUNTIME_MODE="managed", PIPHI_CONTAINER_ID=lab.CONTAINER_ID,
        PIPHI_INTEGRATION_ID=lab.INTEGRATION_ID, PIPHI_INTEGRATION_INTERNAL_TOKEN=lab.INTERNAL_TOKEN,
        LAB_CONFIG_ID=lab.CONFIG_ID,
        PIPHI_TESLA_DATA_DIR=str(tmp_path), PIPHI_TESLA_CLIENT_ID="fixture-client",
        PIPHI_TESLA_CLIENT_SECRET="fixture-secret",
        PIPHI_TESLA_REDIRECT_URI="https://fixture.invalid/oauth/callback",
    )
    legacy = subprocess.run(
        [sys.executable, "-B", "-c", "import piphi_network_tesla_ev.app"],
        cwd=tmp_path, env={**env, "PIPHI_TESLA_FAKE_FLEET": "release-qualification-v1"},
        timeout=15, capture_output=True, text=True,
    )
    assert legacy.returncode and "PIPHI_TESLA_FAKE_FLEET is unsupported" in legacy.stderr
    for phase in ("configure", "regressed", "restart", "removed"):
        subprocess.run(
            [sys.executable, "-B", str(lab.PEERS / "offline_image_runtime.py"), phase],
            cwd=tmp_path, env={**env, "LAB_NEXT_SAMPLE": str(int(phase == "restart"))},
            timeout=30, check=True,
        )
    return [json.loads((tmp_path / f"{phase}.json").read_text()) for phase in ("configure", "restart")]


def test_image_peer_durable_runtime(image_evidence):
    assert len(image_evidence) == 2


@pytest.mark.parametrize("field", ["sample_time", "online"])
def test_cached_measurements_match_fleet(image_evidence, field):
    assert [item[field] for item in image_evidence] == [True, True]


@pytest.mark.parametrize("legacy", ["rejected", "unrelated_failure", "accepted"])
def test_image_lab_isolates_injected_peer_from_default_startup(monkeypatch, legacy):
    commands = []
    args = argparse.Namespace(
        image="synthetic:local", version="1", revision="rev", manifest_sha256="m", behaviors_sha256="b",
    )

    def synthetic(*command, check=True):
        commands.append(command)
        output = ""
        if command[1:3] == ("image", "inspect"):
            output = json.dumps([{"Config": {
                "User": "piphi", "Volumes": {"/var/lib/piphi/tesla-ev": {}},
                "Labels": {"org.opencontainers.image.version": "1", "org.opencontainers.image.revision": "rev",
                           "io.piphi.manifest.sha256": "m", "io.piphi.behaviors.sha256": "b"},
            }}])
        elif command[1] == "inspect":
            output = json.dumps({"Status": "exited", "ExitCode": int(legacy != "accepted")})
        elif command[1] == "logs" and legacy != "unrelated_failure":
            output = "RuntimeError: PIPHI_TESLA_FAKE_FLEET is unsupported; refusing to start"
        elif command[1] == "exec" and "tesla-telemetry.json" in command[5]:
            output = json.dumps([{"device_id": "tesla-vehicle-test", "group": group,
                                  "checks": {"sample_time": True, "online": True}}
                                 for group in ("climate", "summary", "vehicle")])
        elif command[1] == "exec":
            path = command[7].split(":3090")[-1]
            expected = int(command[-1])
            if expected == 401:
                output = "{}"
            elif path == "/health":
                output = '{"status":"ok"}'
            elif path == "/oauth/start":
                output = '{"authorization_url":"https://auth.tesla.com/oauth2/v3/authorize?state=test"}'
            elif path.startswith("/oauth/callback"):
                output = '{"oauth_session":"session"}'
            elif path == "/entities":
                injected = "--mount" in next(c for c in reversed(commands) if c[1] == "run")
                removed = any(c[1] == "exec" and len(c) > 7 and c[7].endswith("/deconfigure") for c in commands)
                output = json.dumps({"entities": [{"deviceId": "tesla-vehicle-test"}] if injected and not removed else []})
            elif path == "/deconfigure":
                count = sum(c[1] == "exec" and len(c) > 7 and c[7].endswith("/deconfigure") for c in commands)
                output = json.dumps({"removed": count == 1})
            elif path == "/command":
                count = sum(c[1] == "exec" and len(c) > 7 and c[7].endswith("/command") and c[-1] == "200" for c in commands)
                output = json.dumps({"status": "succeeded", "replayed": count in {2, 3, 4}})
            else:
                output = "{}"
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(lab, "run", synthetic)
    if legacy != "rejected":
        with pytest.raises(AssertionError, match="legacy"):
            lab.qualify(args)
        return
    result = lab.qualify(args)
    runs = [c for c in commands if c[1] == "run"]
    assert len(runs) == 5
    for cmd in runs:
        assert cmd[cmd.index("--network") + 1] == "none"
        assert "--read-only" in cmd and "--cap-drop" in cmd
    untouched, negative, first, restart, removed = runs
    assert "LAB_NEXT_SAMPLE=0" in first and "LAB_NEXT_SAMPLE=1" in restart
    for cmd in (untouched, negative):
        assert "--mount" not in cmd and cmd[-1] == args.image
    assert not any("FAKE_FLEET" in arg for arg in untouched)
    assert "PIPHI_TESLA_FAKE_FLEET=release-qualification-v1" in negative
    for cmd in (first, restart, removed):
        assert f"PIPHI_INTEGRATION_ID={lab.INTEGRATION_ID}" in cmd
        assert cmd[cmd.index("--volume") + 1] == first[first.index("--volume") + 1]
        assert not any("FAKE_FLEET" in arg for arg in cmd)
        assert "PIPHI_TESLA_REDIRECT_URI=https://fixture.invalid/oauth/callback" in cmd
        mounts = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--mount"]
        assert mounts and all("readonly" in mount for mount in mounts)
    assert result["removal_persisted"] and result["telemetry_verified"]
    assert result["injected_peer"] and not result["live_account_qualification"]
