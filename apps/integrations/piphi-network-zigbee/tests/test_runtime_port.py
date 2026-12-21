import asyncio
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
import uvicorn

from piphi_network_zigbee import lifecycle, main, persistence, state

ROOT = Path(__file__).resolve().parents[1]


def test_unwritable_predecessor_blocks_startup_before_subscription(monkeypatch, tmp_path):
    target = tmp_path / "zigbee" / "configs.json"
    target.parent.mkdir()
    target.write_text('{"previous": {"friendly_name": "saved", "ieee_address": "0x00158d0000000001"}}')
    before = target.read_bytes()
    monkeypatch.setenv("PIPHI_ZIGBEE_STATE_PATH", str(target))
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", "managed")
    subscriptions = []
    monkeypatch.setattr(lifecycle, "reconcile_mqtt_subscriptions", lambda: subscriptions.append(state.registry.ids()))

    def deny_write(*args, **kwargs):
        raise PermissionError("read-only predecessor")

    with monkeypatch.context() as blocked:
        blocked.setattr("tempfile.NamedTemporaryFile", deny_write)
        with pytest.raises(RuntimeError, match="zigbee.state_unwritable.*10001.*restore"):
            asyncio.run(lifecycle.startup_sync(None, None))
    assert not subscriptions
    assert target.read_bytes() == before
    assert list(target.parent.iterdir()) == [target]
    assert "previous" not in state.registry.ids()
    try:
        asyncio.run(lifecycle.startup_sync(None, None))
        assert "previous" in subscriptions[0]
        assert persistence.load_entries()["previous"]["friendly_name"] == "saved"
        assert list(target.parent.iterdir()) == [target]
    finally:
        state.registry.remove("previous")


def test_core_runtime_and_replacement_mount():
    manifest = json.loads((ROOT / "src/manifest.json").read_text())
    container = manifest["runtime"]["linux"]["container"]
    assert manifest["runtime_contract"] == {"version": 1, "port_binding": "core_allocated", "port_env": "PORT"}
    assert container["ports"] == [{"container": 8730}]
    assert container["environment"]["ZIGBEE2MQTT_SIDECAR_URL"] == "http://127.0.0.1:8720"
    assert [v["container"] for v in container["volumes"]] == ["/var/lib/piphi"]
    assert 'CMD ["piphi_network_zigbee"]' in (ROOT / "Dockerfile").read_text()


@pytest.mark.parametrize("mode,network,address", [
    ("managed", "host", "127.0.0.1"),
    ("managed", "bridge", "0.0.0.0"),
    ("managed", "", "0.0.0.0"),
    ("standalone", "host", "0.0.0.0"),
])
def test_listener_and_health(monkeypatch, tmp_path, mode, network, address):
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"), prepend=os.pathsep)
    monkeypatch.setenv("PIPHI_ZIGBEE_STATE_PATH", str(tmp_path / "zigbee/configs.json"))
    monkeypatch.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(tmp_path / "ledger.db"))
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "19bbefb0-3627-4374-8150-88ac3359f006")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "managed-test-token")
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", mode)
    monkeypatch.setenv("PIPHI_RUNTIME_NETWORK_MODE", network)
    monkeypatch.delenv("PORT", raising=False)
    assert main.runtime_port() == 8730
    for generation in ([17, 18] if network == "host" and mode == "managed" else [17]):
        with socket.socket() as reservation:
            reservation.bind((address, 0))
            monkeypatch.setenv("PORT", str(reservation.getsockname()[1]))
        result = subprocess.run([sys.executable, __file__, address, str(generation)], timeout=40,
                                stderr=subprocess.PIPE, text=True)
        assert result.returncode == 0, result.stderr
        assert "--- Logging error ---" not in result.stderr


def run_listener(monkeypatch, address, generation):
    monkeypatch.setattr(state.SidecarMessageSubscriber, "start", lambda sub: setattr(sub, "status", "running"))
    identity = os.environ["PIPHI_CONTAINER_ID"]
    headers = {"X-Container-Id": identity, "X-PiPhi-Integration-Token": "managed-test-token"}
    config = json.loads((ROOT / "examples/config.json").read_text())
    config.update(config_id=config["id"], container_id=identity, alias="Saved sensor")
    unused_tcp_port = int(os.environ["PORT"])
    observed = []

    async def observe(server):
        observed.extend(s.getsockname() for listener in server.servers for s in listener.sockets)
        assert observed == [(address, unused_tcp_port)]
        assert state.runtime.auth.resolve() == (identity, "managed-test-token")
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{unused_tcp_port}", trust_env=False) as client:
            response = await client.get("/health")
            assert response.status_code == 200
            assert response.json()
            assert (await client.get("/entities")).status_code == 401
            if generation == 18:
                restored = (await client.get("/entities", headers=headers)).json()["entities"]
                assert restored[0]["name"] == "Saved sensor"
            config["alias"] = "Replayed sensor" if generation == 18 else "Saved sensor"
            snapshot = {"container_id": identity, "generation": generation, "configs": [config]}
            invalid_headers = [{"X-PiPhi-Integration-Token": "wrong"}]
            if os.environ["PIPHI_RUNTIME_MODE"] == "managed":
                invalid_headers.append({"X-Container-Id": "wrong"})
                stale = await client.post("/config/sync", json=snapshot | {"container_id": "wrong"}, headers=headers)
                assert stale.status_code == 401
                foreign = snapshot | {"configs": [config | {"container_id": "wrong"}]}
                assert (await client.post("/config/sync", json=foreign, headers=headers)).status_code == 401
                with monkeypatch.context() as missing:
                    missing.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
                    assert (await client.post("/config/sync", json=snapshot, headers=headers)).status_code == 503
            for invalid in invalid_headers:
                rejected = await client.post("/config/sync", json=snapshot, headers=headers | invalid)
                assert rejected.status_code == 401
            ack = await client.post("/config/sync", json=snapshot, headers=headers)
            assert ack.status_code == 200, ack.text
            assert ack.json()["generation"] == generation
            assert ack.json()["container_id"] == identity
            entities = (await client.get("/entities", headers=headers)).json()["entities"]
            assert [(e["config_id"], e["name"]) for e in entities] == [(config["id"], config["alias"])]
            assert (await client.get("/health")).status_code == 200
        if address == "127.0.0.1":
            docker = (ROOT / "Dockerfile").read_text()
            command = json.loads(docker.split("HEALTHCHECK")[1].split("CMD ", 1)[1].splitlines()[0])
            await asyncio.to_thread(
                subprocess.run, [sys.executable, *command[1:]], cwd=ROOT / "src",
                env={**os.environ, "NO_PROXY": "*"}, timeout=10, check=True,
            )

    monkeypatch.setattr(uvicorn.Server, "main_loop", observe)
    main.main()
    assert observed == [(address, unused_tcp_port)]


if __name__ == "__main__":
    with pytest.MonkeyPatch.context() as patches:
        run_listener(patches, sys.argv[1], int(sys.argv[2]))
