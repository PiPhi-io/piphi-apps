"""Core handoff: run with Core dependencies and PIPHI_APP_PYTHON pointing at
a Python with the Bambu Lab, I2C and SPI runtime dependencies installed.
"""

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
CORE = Path(os.environ.get("PIPHI_CORE_ROOT", ROOT.parent / "PiPhi-Network-Core"))
LEDGER = "PIPHI_AUTOMATION_LEDGER_PATH"
TOKEN = "PIPHI_INTEGRATION_INTERNAL_TOKEN"
APPS = {
    "bambu-lab": ("manifest.json", "/var/lib/piphi"),
    "i2c": ("src/manifest.json", "/.piphinetwork"),
    "spi": ("src/manifest.json", "/.piphinetwork"),
}


@contextmanager
def offline():
    """Deny external connections, including errors swallowed by background tasks."""
    attempts = []
    connect = socket.socket.connect

    def deny(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("unexpected outbound I/O in ledger test")

    def guarded_connect(sock, address):
        # Windows asyncio uses Python's loopback socketpair for its wakeup pipe.
        if sys._getframe(1).f_code is getattr(socket.socketpair, "__code__", None):
            return connect(sock, address)
        deny()

    with ExitStack() as stack:
        stack.enter_context(patch.object(socket.socket, "connect", guarded_connect))
        for owner, methods in (
            (socket.socket, ("connect_ex", "sendto")),
            (socket, ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr")),
        ):
            for method in methods:
                stack.enter_context(patch.object(owner, method, deny))
        yield
    if attempts:
        raise AssertionError("outbound I/O was attempted and suppressed")


def container(name):
    root = ROOT / "apps/integrations" / f"piphi-network-{name}"
    manifest, _ = APPS[name]
    return json.loads((root / manifest).read_text())["runtime"]["linux"]["container"]


class LedgerTests(unittest.TestCase):
    def test_fresh_install_has_one_writable_ledger_mount(self):
        for name, (_, destination) in APPS.items():
            with self.subTest(app=name):
                expected = [] if destination == "/.piphinetwork" else [
                    {"host": f"piphi-network-{name}-data", "container": destination, "mode": "rw"}
                ]
                self.assertEqual(container(name).get("volumes", []), expected)
                self.assertEqual(container(name)["environment"].get(LEDGER),
                                 f"{destination}/automation-actions.sqlite3")

    @unittest.skipUnless("PIPHI_APP_PYTHON" in os.environ, "requires Core and app environments")
    @offline()
    def test_core_reuses_inspected_volume_and_replays_after_replacement(self):
        core_paths = [str(CORE / "src/piphi_network_core"), str(CORE / "src")]
        settings = {
            "DEBUG": "false", "NETWORK_ENV": "test", "NETWORK_URL": "https://test.invalid",
            "VERSION": "0.0.0", "PORT": "8000", "API_VERSION": "v1", "DBUSER": "test",
            "DBPASSWORD": "test", "DBPORT": "5432", "REGISTRY": "test.invalid",
            "AUTH_SECRET_KEY": uuid4().hex,
        }
        with patch.dict(os.environ, settings), patch.object(sys, "path", [*core_paths, *sys.path]):
            from fastapi import HTTPException
            from integrations.routes import runtime_provisioning as provisioning
            from integrations.schema import RunImageRequest

        for name, (_, destination) in APPS.items():
            with self.subTest(app=name), tempfile.TemporaryDirectory() as tmp:
                runtime = SimpleNamespace(integration_id=uuid4(), container_id=uuid4())
                labels = {"io.piphi.integration-id": str(runtime.integration_id),
                          "io.piphi.runtime-id": str(runtime.container_id)}
                managed = {"/.piphinetwork": str(Path(tmp) / "managed")}
                mounts = [{"Type": "bind", "Destination": "/.piphinetwork",
                           "Source": managed["/.piphinetwork"], "RW": True}]
                previous = SimpleNamespace(attrs={"Mounts": mounts, "Config": {"Labels": labels}})
                engine = Mock()

                def replace(volumes, *, previous=previous, managed=managed, engine=engine, runtime=runtime):
                    with patch.object(provisioning, "_volume_installation_id", AsyncMock(return_value=uuid4())):
                        return asyncio.run(provisioning._replacement_volume_bindings(
                            volumes, previous, managed, docker_api=engine, db_session=None, runtime=runtime,
                        ))

                request = RunImageRequest.model_validate(container(name))
                if destination in managed:
                    # Core validates the bind, then reattaches it outside the helper.
                    with patch.dict(mounts[0], Type="volume", Name="a" * 64):
                        with self.assertRaises(HTTPException) as conflict:
                            replace(request.volumes)
                        self.assertEqual(conflict.exception.status_code, 409)
                        self.assertEqual(conflict.exception.detail["reason_code"], "docker.managed_mount_mismatch")
                    self.assertEqual(replace(request.volumes), {})
                    volume = Path(managed[destination])
                else:
                    source = "a" * 64
                    mounts.append({"Type": "volume", "Name": source, "Destination": destination,
                                   "Source": f"/var/lib/docker/volumes/{source}/_data", "RW": True})
                    engine.volumes.get.return_value.attrs = {"Name": source, "Labels": None}
                    with self.assertRaises(HTTPException) as conflict:
                        replace([])
                    self.assertEqual(conflict.exception.status_code, 409)
                    self.assertEqual(conflict.exception.detail["reason_code"], "docker.mount_migration_required")
                    bindings = replace(request.volumes)
                    self.assertEqual(bindings, {source: {"bind": destination, "mode": "rw"}})
                    engine.volumes.get.assert_called_once_with(source)
                    engine.volumes.create.assert_not_called()
                    volume = Path(tmp) / source
                volume.mkdir()
                first = volume / "automation-actions.sqlite3"
                ledger = PurePosixPath(request.environment[LEDGER])
                replacement = volume / ledger.relative_to(destination)
                for phase, path in [("first", first), ("replacement", replacement)]:
                    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PIPHI_")}
                    env[TOKEN] = uuid4().hex
                    env["PIPHI_CONTAINER_ID"] = str(runtime.container_id)
                    env[LEDGER] = str(path)
                    subprocess.run([os.environ["PIPHI_APP_PYTHON"], "-B", __file__, name, phase],
                                   cwd=tmp, env=env, check=True, timeout=30)
                    self.assertTrue(first.is_file())


@offline()
def refresh(name, replay):
    from fastapi.testclient import TestClient

    sys.path.insert(0, str(ROOT / "apps/integrations" / f"piphi-network-{name}" / "src"))
    headers = {"X-PiPhi-Integration-Token": os.environ[TOKEN],
               "X-Container-Id": os.environ["PIPHI_CONTAINER_ID"]}
    payload = {"command": "refresh", "device_id": "demo", "config_id": "demo"}
    key = {"X-PiPhi-Idempotency-Key": "ledger-refresh-1"}
    if name == "bambu-lab":
        from piphi_network_bambu_lab import state
        from piphi_network_bambu_lab.main import app
        from piphi_network_bambu_lab.mqtt_client import PrinterMqttSession

        session = PrinterMqttSession(
            host="printer.invalid", serial="TEST12345", access_code=uuid4().hex,
            on_report=lambda _: None, on_offline=lambda: None,
        )
        operation = Mock(return_value=SimpleNamespace(rc=0))
        session._client = SimpleNamespace(publish=operation)
        session.connected = True
        state.registry.set("demo", {"config_id": "demo", "device_id": "demo"})
    else:
        if name == "i2c":
            from piphi_network_i2c import create_app, sensors, state
            from piphi_network_i2c.routes import commands
        elif name == "spi":
            from piphi_network_spi import create_app, sensors, state
            from piphi_network_spi.routes import commands
        else:
            raise ValueError("Unknown ledger fixture")

        app = create_app()
        config = {"id": "demo", "adapter": "mock", "sensor_model": "bme680"}

        def sample(target):
            assert isinstance(target, sensors.SensorConfig)
            assert (target.adapter, target.sensor_model) == ("mock", "bme680")
            # Configuration and a fresh read on a replacement cannot satisfy replay.
            value = 19.0 if operation.call_count == 1 else (25.0 if replay else 21.5)
            return {"connected": True, "temperature_c": value}

        operation = Mock(side_effect=sample)

    # No lifespan: never start a production listener, printer or bus backend.
    with ExitStack() as stack:
        client = TestClient(app, headers=headers)
        stack.callback(client.close)
        unauthorized = client.post("/command", headers={**key, "X-PiPhi-Integration-Token": "wrong"}, json=payload)
        assert unauthorized.status_code == 401
        if name == "bambu-lab":
            stack.enter_context(patch.dict(state._sessions, {"demo": session}))
        else:
            assert client.post("/config", json=config).status_code == 503
            stack.enter_context(patch.object(sensors, "require_backend", return_value=None))
            stack.enter_context(patch.object(state, "read_state", operation))
            stack.enter_context(patch.object(commands, "read_state", operation))
            stack.enter_context(patch.object(state, "schedule_telemetry_delivery"))
            client.post("/config", json=config).raise_for_status()
            assert operation.call_count == 1
        response = client.post("/command", headers=key, json=payload)
    response.raise_for_status()
    body = response.json()
    assert body["replayed"] is replay, body
    if name == "bambu-lab":
        assert body["status"] == "success" and body["requested"] is True, body
        assert operation.call_count == (0 if replay else 1)
        if not replay:
            topic, packet = operation.call_args.args
            assert topic == "device/TEST12345/request"
            assert json.loads(packet)["pushing"]["command"] == "pushall"
    else:
        assert body["ok"] and body["state"]["temperature_c"] == 21.5, body
        assert operation.call_count == (1 if replay else 2)


if __name__ == "__main__":
    refresh(sys.argv[1], sys.argv[2] == "replacement")
