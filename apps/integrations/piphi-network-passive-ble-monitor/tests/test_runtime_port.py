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

from piphi_network_passive_ble_monitor import lifecycle, main, state
from piphi_network_passive_ble_monitor.bthome import BTHOME_UUID
from piphi_network_passive_ble_monitor.gateway import Observation, ObservationPage

ROOT = Path(__file__).resolve().parents[1]


def test_missing_managed_mount_is_not_created_by_ledger(tmp_path):
    mount = tmp_path / "missing"
    result = subprocess.run(
        [sys.executable, "-c", "import piphi_network_passive_ble_monitor.main"],
        cwd=ROOT / "src", capture_output=True, text=True, timeout=30,
        env={**os.environ, "PIPHI_RUNTIME_MODE": "managed",
             "PIPHI_BLE_MONITOR_STATE_PATH": str(mount / "state.json"),
             "PIPHI_AUTOMATION_LEDGER_PATH": str(mount / "ledger.db")},
    )
    assert not mount.exists()
    assert result.returncode != 0 and "passive_ble.storage_unavailable" in result.stderr


@pytest.mark.parametrize("failure", ["unwritable", "corrupt", "missing_directory"])
def test_managed_storage_failure_prevents_replay(monkeypatch, tmp_path, failure):
    path = tmp_path / "checkpoint" / "state.json"
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", "managed")
    monkeypatch.setenv("PIPHI_BLE_MONITOR_STATE_PATH", str(path))
    monkeypatch.setattr(lifecycle, "rehydrate_runtime_configs", lambda **kw: pytest.fail("replay started"))
    original = b"invalid" if failure == "corrupt" else b'{"schema_version":1,"entries":{}}'
    if failure != "missing_directory":
        path.parent.mkdir()
        path.write_bytes(original)
    if failure == "unwritable":
        def deny(*args, **kwargs):
            raise PermissionError("predecessor is read-only")

        monkeypatch.setattr("tempfile.NamedTemporaryFile", deny)
    with pytest.raises(RuntimeError, match="passive_ble.storage_unavailable"):
        asyncio.run(lifecycle.startup_sync(None, None))
    if failure == "missing_directory":
        assert not path.parent.exists()
    else:
        assert path.read_bytes() == original
        assert list(path.parent.iterdir()) == [path]


def test_core_runtime_and_replacement_mount():
    manifest = json.loads((ROOT / "manifest.json").read_text())
    container = manifest["runtime"]["linux"]["container"]
    assert manifest["runtime_contract"] == {"version": 1, "port_binding": "core_allocated", "port_env": "PORT"}
    assert container["ports"] == [{"container": 4204}]
    assert "gateway_url" in manifest["config"]["editable_fields"]
    assert "PIPHI_BLE_GATEWAY_URL" not in container["environment"]
    assert container["volumes"] == [{
        "host": "piphi-network-passive-ble-monitor-data",
        "container": "/var/lib/piphi/passive-ble",
        "mode": "rw",
    }]
    assert "install -d -o 65532 -g 65532 -m 0700 /var/lib/piphi/passive-ble" in (ROOT / "Dockerfile").read_text()
    assert 'ENTRYPOINT ["piphi_network_passive_ble_monitor"]' in (ROOT / "Dockerfile").read_text()


@pytest.mark.parametrize("mode,network,address", [
    ("managed", "host", "127.0.0.1"),
    ("managed", "bridge", "0.0.0.0"),
    ("managed", "", "0.0.0.0"),
    ("standalone", "host", "0.0.0.0"),
])
def test_listener_and_health(monkeypatch, tmp_path, mode, network, address):
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"), prepend=os.pathsep)
    monkeypatch.setenv("PIPHI_BLE_MONITOR_STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(tmp_path / "ledger.db"))
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "19bbefb0-3627-4374-8150-88ac3359f006")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "managed-test-token")
    monkeypatch.setenv("PIPHI_CORE_BASE_URL", "http://core.test")
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", mode)
    monkeypatch.setenv("PIPHI_RUNTIME_NETWORK_MODE", network)
    monkeypatch.delenv("PORT", raising=False)
    assert main.runtime_port() == 4204
    for generation in ([17, 18] if network == "host" and mode == "managed" else [17]):
        with socket.socket() as reservation:
            reservation.bind((address, 0))
            monkeypatch.setenv("PORT", str(reservation.getsockname()[1]))
        subprocess.run([sys.executable, __file__, address, str(generation)], timeout=40, check=True)


def run_listener(monkeypatch, address, generation):
    from conftest import EmptyGateway

    class PredecessorGateway(EmptyGateway):
        async def snapshot(self, consumer_id, *, after=0):
            observation = Observation(
                1, config["device_handle"], "receiver", "local", 1000, "2026-01-01T00:00:00+00:00",
                True, -61, None, False, "random", (BTHOME_UUID,), {}, {BTHOME_UUID: bytes.fromhex("4002c409")},
            )
            return ObservationPage((observation,), 1, True)

    gateway = PredecessorGateway if generation == 17 else EmptyGateway
    monkeypatch.setattr(state, "gateway_client", lambda config: gateway())
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kwargs: None)
    identity = os.environ["PIPHI_CONTAINER_ID"]
    headers = {"X-Container-Id": identity, "X-PiPhi-Integration-Token": "managed-test-token"}
    config = json.loads((ROOT / "examples/config.json").read_text())
    config.update(config_id=config["id"], container_id=identity, alias="Saved sensor")
    startup_requests = []
    send = httpx.AsyncHTTPTransport.handle_async_request

    async def local_only(transport, request):
        if request.url.host == "127.0.0.1" and request.url.port == unused_tcp_port:
            return await send(transport, request)
        assert request.url.host == "core.test"
        if request.method == "GET":
            startup_requests.append(request)
            return httpx.Response(200, json=[{"config_data": config}] if generation == 18 else [])
        return httpx.Response(200, json={})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", local_only)
    unused_tcp_port = int(os.environ["PORT"])
    observed = []

    async def observe(server):
        observed.extend(s.getsockname() for listener in server.servers for s in listener.sockets)
        assert observed == [(address, unused_tcp_port)]
        request, = startup_requests
        assert request.url.params["container_id"] == identity
        assert all(request.headers[key] == value for key, value in headers.items())
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{unused_tcp_port}", trust_env=False) as client:
            response = await client.get("/health")
            assert response.status_code == 200
            assert response.json()
            assert (await client.get("/entities")).status_code == 401
            if generation == 18:
                restored = (await client.get("/state", headers=headers)).json()["entries"][config["id"]]
                assert restored["latest_state"]["temperature_c"] == 25.0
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
            entries = (await client.get("/state", headers=headers)).json()["entries"]
            measurement = entries[config["id"]]["latest_state"]
            assert measurement["temperature_c"] == 25.0
            assert measurement["last_measurement_at"] == "2026-01-01T00:00:00+00:00"
            assert not measurement["observation_fresh"] and not measurement["sensor_available"]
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
