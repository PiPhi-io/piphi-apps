import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException

from piphi_network_modbus import state
from piphi_network_modbus.lifecycle import startup_sync
from piphi_network_modbus.main import app
from piphi_network_modbus.schemas import DeviceConfig

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def isolated_events(monkeypatch):
    monkeypatch.setattr(state.registry, "recent_events", [])
    monkeypatch.setattr(state, "_removal_holds", set())


def confirmation(config, values):
    if config.transport == "rtu_sidecar":
        return {"ok": True, "point_ids": ["left", "right"], "values": values}
    return values


@pytest.fixture(params=["tcp", "rtu_sidecar"])
def rig(request, core_headers, monkeypatch):
    serial = request.param == "rtu_sidecar"
    config = DeviceConfig.model_validate({
        "id": "panel", "container_id": core_headers["X-Container-Id"],
        "transport": request.param, "host": "127.0.0.1:502",
        "serial_port": "/dev/serial/by-id/panel" if serial else None,
        "writes_enabled": True,
        "points": [
            {"id": key, "name": key, "area": "coil", "unit_id": 1, "address": address,
             "data_type": "bool", "writable": True}
            for address, key in enumerate(("left", "right"))
        ],
        "coil_commands": [{
            "id": "pulse", "name": "Pulse", "point_ids": ["left", "right"],
            "values": [True, True], "reset_values": [False, False],
            "pulse_seconds": 0.05, "idempotency": "non_idempotent",
        }],
    })
    snapshot = {"connected": True, "points": [{"quality": "good"}]}
    client = SimpleNamespace(
        name="127.0.0.1", port=502, transport=request.param, base_url="http://sidecar",
        configure=AsyncMock(return_value={"status": "configured", "config_id": "panel"}),
        deconfigure=AsyncMock(), close=AsyncMock(),
        snapshot=AsyncMock(return_value=snapshot), write_coils=AsyncMock(),
    )
    monkeypatch.setattr(state, "sidecar_client_factory", lambda: client)
    monkeypatch.setattr(state, "tcp_client_factory", lambda *a, **kw: client)
    monkeypatch.setattr(state, "_store_tcp_snapshot", lambda *a: None)
    monkeypatch.setattr(state, "sync_sidecar_entry", AsyncMock())
    monkeypatch.setattr(state, "sync_tcp_entry", AsyncMock())
    execute = state.execute_sidecar_command if serial else state.execute_tcp_command

    async def pulse():
        return await execute(config_id="panel", device_id="panel", command="run_coil_command",
                             args={"command_id": "pulse"})

    return config, client, pulse


@pytest.mark.parametrize("kind", ["individual", "composite", "steady"])
async def test_writes_exclude_lifecycle_and_reverse_race(rig, kind):
    config, client, _ = rig
    raw = config.model_dump()
    raw["coil_commands"].append({
        "id": "steady", "name": "Set", "point_ids": ["left", "right"],
        "values": [True, False], "idempotency": "idempotent",
    })
    raw["composites"] = [{
        "id": "lamp", "name": "Lamp", "entity_type": "light", "state_points": {"power": "left"},
        "commands": {"turn_on": {"point_id": "left", "value": True}},
    }]
    config = DeviceConfig.model_validate(raw)
    entered, release = asyncio.Event(), asyncio.Event()

    async def write(*args):
        entered.set()
        await release.wait()
        return args[-1]

    client.write = client.write_point = client.write_coils = AsyncMock(side_effect=write)
    execute = state.execute_tcp_command if config.transport == "tcp" else state.execute_sidecar_command
    device, command, args = {
        "individual": ("panel:left", "set_value", {"value": True}),
        "composite": ("panel:lamp", "turn_on", {}),
        "steady": ("panel", "run_coil_command", {"command_id": "steady"}),
    }[kind]

    async def invoke():
        await execute(config_id="panel", device_id=device, command=command, args=args)

    await state.apply_config(config)
    state.point_models["panel"] = [{"device_id": "panel:left", "point_id": "left"}]
    task = asyncio.create_task(invoke())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        with pytest.raises(state.TargetConflict):
            await state.remove_config("panel")
        with pytest.raises(state.TargetConflict):
            await state.apply_config(config)
        with pytest.raises(state.TargetConflict):
            await invoke()
        release.set()
        await task
        with state._exclusive_target("panel"):
            with pytest.raises(state.TargetConflict):
                await invoke()
        assert client.write.await_count == 1
    finally:
        release.set()
        await task
        await state.remove_config("panel")


@pytest.fixture
def removal(monkeypatch, core_headers):
    config = DeviceConfig.model_validate({
        "id": "bus", "container_id": "secured-container", "host": "sidecar",
        "transport": "rtu_sidecar", "serial_port": "/dev/serial/by-id/private-panel",
        "writes_enabled": True, "api_key": "private-api-key",
        "points": [{"id": "left", "name": "Left", "area": "coil", "unit_id": 1,
                    "address": 0, "data_type": "bool", "writable": True}],
    })
    client = SimpleNamespace(
        base_url="http://piphi-modbus-rtu-sidecar:4212",
        configure=AsyncMock(return_value={"status": "configured", "config_id": "bus"}),
        snapshot=AsyncMock(return_value={"connected": True, "points": []}),
        deconfigure=AsyncMock(side_effect=state.SidecarError("private")), write=AsyncMock(),
    )
    monkeypatch.setattr(state, "sidecar_client_factory", lambda: client)
    monkeypatch.setenv("PIPHI_MODBUS_SIDECAR_TOKEN", "private-sidecar-token")
    return config, client


async def test_cleanup_is_durable_before_dispatch_and_survives_cancellation(removal, tmp_path):
    config, client = removal
    await state.apply_config(config)

    async def interrupted(key):
        assert state.registry.get(key) is None
        script = """
import asyncio, sys
from unittest.mock import AsyncMock
from piphi_network_modbus import state
from piphi_network_modbus.schemas import DeviceConfig
async def check():
    client = state.ModbusSidecarClient()
    client.deconfigure = AsyncMock(side_effect=state.SidecarError("offline"))
    client.configure = AsyncMock(side_effect=AssertionError("stale apply"))
    state.sidecar_client_factory = lambda: client
    try:
        await state.apply_config(DeviceConfig.model_validate_json(sys.stdin.read()))
    except state.TargetConflict:
        pass
    else:
        raise AssertionError("target re-enabled")
    try:
        await state.remove_config("bus")
    except state.HTTPException as exc:
        assert exc.status_code == 503
    else:
        raise AssertionError("false absence")
    client.deconfigure.assert_awaited_once_with("bus")
asyncio.run(check())
"""
        child = subprocess.run(
            [sys.executable, "-c", script], cwd=tmp_path, text=True, capture_output=True,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")},
            input=config.model_dump_json(), timeout=15,
        )
        assert child.returncode == 0, child.stderr
        raise asyncio.CancelledError

    client.deconfigure.side_effect = interrupted
    try:
        with pytest.raises(asyncio.CancelledError):
            await state.remove_config("bus")
        data = Path(os.environ["PIPHI_MODBUS_PULSE_JOURNAL_PATH"]).read_bytes()
        for secret in (b"private-api-key", b"private-panel", b"secured-token", b"private-sidecar-token"):
            assert secret not in data
    finally:
        client.deconfigure.side_effect = None
        await state.remove_config("bus")


@pytest.mark.parametrize("mount", [True, False])
async def test_restart_filters_pending_before_mount_and_core(removal, monkeypatch, tmp_path, mount):
    config, client = removal
    await state.apply_config(config)
    try:
        with pytest.raises(HTTPException):
            await state.remove_config("bus")
        state._removal_holds.clear()
        path = tmp_path / "snapshot.json"
        monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
        stale = config.model_dump(mode="json", exclude_none=True)
        sibling = {"id": "sibling", "host": "127.0.0.1"}
        path.write_text(json.dumps({"container_id": "secured-container", "configs": [stale] if mount else []}))
        rows = [{"config_data": row} for row in (stale, sibling)]
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=rows))) as core:
            await startup_sync(state.runtime, core)
        assert state.registry.get("sibling") is not None
        assert state.registry.get("bus") is None
        assert client.configure.await_count == client.deconfigure.await_count == 1
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "other")
        with pytest.raises(HTTPException):
            await state.remove_config("bus")
        assert client.deconfigure.await_count == 1
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "secured-container")
        client.deconfigure.side_effect = None
        assert await state.remove_config("bus")
        assert client.deconfigure.await_count == 2
    finally:
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "secured-container")
        client.deconfigure.side_effect = None
        await state.remove_config("bus")
        await state.remove_config("sibling")


async def test_unwritable_cleanup_holds_before_effects(removal, monkeypatch, tmp_path):
    config, client = removal
    await state.apply_config(config)
    try:
        with monkeypatch.context() as broken:
            broken.setenv("PIPHI_MODBUS_PULSE_JOURNAL_PATH", str(tmp_path))
            with pytest.raises(HTTPException) as failure:
                await state.remove_config("bus")
            assert failure.value.status_code == 503
            client.deconfigure.assert_not_called()
        with pytest.raises(state.TargetConflict):
            await state.apply_config(config)
        with pytest.raises(state.TargetConflict):
            await state.execute_sidecar_command(config_id="bus", device_id="bus:left",
                                                command="set_value", args={"value": True})
        client.write.assert_not_called()
    finally:
        client.deconfigure.side_effect = None
        await state.remove_config("bus")


async def test_journal_failure_does_not_strand_local_tcp_cleanup(monkeypatch, tmp_path):
    client = SimpleNamespace(close=AsyncMock(), snapshot=AsyncMock(return_value={"points": [{"quality": "good"}]}))
    monkeypatch.setattr(state, "tcp_client_factory", lambda *a, **kw: client)
    monkeypatch.setattr(state, "_store_tcp_snapshot", lambda *a: None)
    config = DeviceConfig.model_validate({
        "id": "local", "host": "127.0.0.1",
        "points": [{"id": "meter", "name": "Meter", "unit_id": 1, "address": 0}],
    })
    await state.apply_config(config)
    try:
        with monkeypatch.context() as broken:
            broken.setenv("PIPHI_MODBUS_PULSE_JOURNAL_PATH", str(tmp_path))
            assert await state.remove_config("local")
        assert state.registry.get("local") is None
        client.close.assert_awaited_once()
    finally:
        state.registry.remove("local")
        state.tcp_clients.pop("local", None)


async def test_failed_commit_and_peer_change_hold_reservation(removal):
    config, client = removal
    await state.apply_config(config)
    path = Path(os.environ["PIPHI_MODBUS_PULSE_JOURNAL_PATH"])
    with pytest.raises(HTTPException):
        await state.remove_config("bus")
    state._removal_holds.clear()
    client.deconfigure.side_effect = None
    peer = client.base_url
    client.base_url = "http://different"
    with pytest.raises(HTTPException):
        await state.remove_config("bus")
    assert client.deconfigure.await_count == 1
    client.base_url = peer
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TRIGGER fail_clear BEFORE DELETE ON serial_removals_v1 "
                   "BEGIN SELECT RAISE(ABORT, 'storage failure'); END")
    with pytest.raises(HTTPException) as exc:
        await state.remove_config("bus")
    assert exc.value.status_code == 503 and client.deconfigure.await_count == 2
    state._removal_holds.clear()
    with pytest.raises(state.TargetConflict):
        await state.apply_config(config.model_copy(update={"transport": "tcp", "serial_port": None}))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TRIGGER fail_clear")
    assert await state.remove_config("bus") is True
    assert await state.remove_config("bus") is False
    assert client.deconfigure.await_count == 3


async def test_snapshot_cannot_remove_then_reapply_pending_alias(removal, core_headers):
    config, client = removal
    await state.apply_config(config)
    with pytest.raises(HTTPException):
        await state.remove_config("bus")
    client.deconfigure.side_effect = None
    state._removal_holds.clear()
    incoming = {**config.model_dump(mode="json"), "id": "different", "config_id": "bus"}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://parent", headers=core_headers) as core:
            response = await core.post("/config/sync", json={
                "container_id": "secured-container", "configs": [incoming],
            })
        assert response.status_code == 409
        assert state.registry.get("bus") is None
        assert client.configure.await_count == client.deconfigure.await_count == 1
    finally:
        await state.remove_config("bus")


@pytest.mark.parametrize("change", ["entry", "permission", "client"])
async def test_network_write_revalidates_after_connect_before_send(monkeypatch, core_headers, change):
    config = DeviceConfig.model_validate({
        "id": "network", "container_id": "secured-container", "host": "127.0.0.1",
        "writes_enabled": True,
        "points": [{"id": "left", "name": "Left", "area": "coil", "unit_id": 1,
                    "address": 0, "data_type": "bool", "writable": True}],
    })
    client = state.ModbusTCPClient(config.host)
    writer = Mock(wait_closed=AsyncMock())
    writer.write.side_effect = AssertionError("sent stale write")

    async def connect():
        await asyncio.sleep(0)
        entry = state.registry.get(config.id)
        if change == "entry":
            state.registry.set(config.id, dict(entry))
        elif change == "client":
            state.tcp_clients.pop(config.id)
        else:
            entry["config"]["writes_enabled"] = False
        client._reader, client._writer = Mock(), writer

    monkeypatch.setattr(client, "_connect_locked", connect)
    monkeypatch.setattr(client, "snapshot", AsyncMock(return_value={"points": [{"quality": "good"}]}))
    monkeypatch.setattr(state, "tcp_client_factory", lambda *a, **kw: client)
    monkeypatch.setattr(state, "_store_tcp_snapshot", lambda *a: None)
    await state.apply_config(config)
    state.point_models[config.id] = [{"device_id": "network:left", "point_id": "left"}]
    try:
        with pytest.raises(state.TargetConflict):
            await state.execute_tcp_command(config_id=config.id, device_id="network:left",
                                            command="set_value", args={"value": True})
        writer.write.assert_not_called()
    finally:
        await state.remove_config(config.id)


async def test_legacy_row_never_dispatched_or_replaced(rig):
    config, client, pulse = rig
    path = os.environ["PIPHI_MODBUS_PULSE_JOURNAL_PATH"]
    row = ("panel", "pulse", '["left","right"]', "[false,false]", 123.0)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE pending_pulse_resets (config_id TEXT, command_id TEXT, "
                   "point_ids TEXT, reset_values TEXT, created_at REAL, PRIMARY KEY(config_id, command_id))")
        db.execute("INSERT INTO pending_pulse_resets VALUES (?,?,?,?,?)", row)
    try:
        await state.apply_config(config)
        client.write_coils.assert_not_called()
        with pytest.raises(ValueError, match="unresolved_pulse"):
            await pulse()
        client.write_coils.assert_not_called()
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT config_id, command_id, point_ids, reset_values, created_at "
                              "FROM pending_pulse_resets").fetchall() == [row]
    finally:
        await state.remove_config(config.id)


@pytest.mark.parametrize("failure", ["activation", "reset"])
async def test_unknown_outcome_survives_restart_replacement_and_retry(rig, failure, monkeypatch):
    config, client, pulse = rig
    activated = confirmation(config, [True, True])
    effects = [TimeoutError()] if failure == "activation" else [activated, TimeoutError()]
    client.write_coils.side_effect = effects
    try:
        await state.apply_config(config)
        with pytest.raises(TimeoutError):
            await pulse()
        assert client.write_coils.await_count == len(effects)
        evidence = state.pending_pulse_resets("panel")
        assert evidence
        client.write_coils.reset_mock(side_effect=True)
        if config.transport == "rtu_sidecar":
            client.deconfigure.side_effect = state.SidecarError("offline")
            try:
                with pytest.raises(HTTPException) as pending:
                    await state.remove_config(config.id)
                assert pending.value.status_code == 503
                assert state.pending_pulse_resets("panel") == evidence
                with pytest.raises(ValueError, match="sidecar_not_configured"):
                    await pulse()
                client.write_coils.assert_not_called()
            finally:
                client.deconfigure.side_effect = None
        await state.remove_config(config.id)
        await state.apply_config(config)
        replacement = config.model_copy(deep=True)
        replacement.host = "127.0.0.2:1502"
        replacement.serial_port = "/dev/serial/by-id/other"
        replacement.points[0].address = 10
        replacement.points[1].address = 11
        replacement.container_id = "other"
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "other")
        await state.apply_config(replacement)
        with pytest.raises(ValueError, match="unresolved_pulse"):
            await pulse()
        client.write_coils.assert_not_called()
        assert state.pending_pulse_resets("panel") == evidence
    finally:
        await state.remove_config(config.id)


@pytest.mark.parametrize("change", ["scope", "endpoint", "profile", "writes_disabled"])
async def test_target_change_during_delay_prevents_reset(rig, monkeypatch, change):
    config, client, pulse = rig
    client.write_coils.return_value = confirmation(config, [True, True])

    async def rotate(_delay):
        current = state.registry.get(config.id)["config"]
        if change == "scope":
            monkeypatch.setenv("PIPHI_CONTAINER_ID", "another")
        elif change == "endpoint":
            if config.transport == "rtu_sidecar":
                current["serial_port"] = "/dev/serial/by-id/other"
            else:
                current["host"] = "127.0.0.2:502"
        elif change == "profile":
            for point in current["points"]:
                point["unit_id"] = 2
        else:
            current["writes_enabled"] = False

    monkeypatch.setattr(state.asyncio, "sleep", rotate)
    try:
        await state.apply_config(config)
        with pytest.raises(ValueError, match="pulse_target"):
            await pulse()
        assert client.write_coils.await_count == 1
        assert state.pending_pulse_resets("panel")
    finally:
        monkeypatch.setenv("PIPHI_CONTAINER_ID", config.container_id)
        await state.remove_config(config.id)


async def test_unknown_confirmation_cannot_clear_evidence(rig):
    config, client, pulse = rig
    activated = confirmation(config, [True, True])
    client.write_coils.side_effect = [activated, {"ok": False, "values": [False, False]}]
    try:
        await state.apply_config(config)
        with pytest.raises(ValueError, match="pulse_confirmation_mismatch"):
            await pulse()
        assert state.polling_diagnostics()["panel"]["unresolved_pulse"]
        assert client.write_coils.await_count == 2
    finally:
        await state.remove_config(config.id)


async def test_ambiguous_endpoint_blocks_assertion(rig):
    config, client, pulse = rig
    if config.transport == "rtu_sidecar":
        config.serial_port = "/dev/ttyUSB0"
    else:
        config.host = "panel.local"
    try:
        await state.apply_config(config)
        with pytest.raises(ValueError, match="pulse_target"):
            await pulse()
        client.write_coils.assert_not_called()
    finally:
        await state.remove_config(config.id)


async def test_reconfiguration_cannot_race_live_pulse(rig, monkeypatch):
    config, client, pulse = rig
    values = [[True, True], [False, False]]
    client.write_coils.side_effect = [confirmation(config, v) for v in values]

    async def race(_delay):
        with pytest.raises(ValueError, match="modbus_target_busy"):
            await state.apply_config(config)
        with pytest.raises(ValueError, match="modbus_target_busy"):
            await state.remove_config(config.id)
        with pytest.raises(ValueError, match="unresolved_pulse"):
            await pulse()

    monkeypatch.setattr(state.asyncio, "sleep", race)
    try:
        await state.apply_config(config)
        await pulse()
        assert [call.args[-1] for call in client.write_coils.await_args_list] == values
    finally:
        await state.remove_config(config.id)


async def test_confirmed_pulse_completes_once(rig):
    config, client, pulse = rig
    values = [[True, True], [False, False]]
    client.write_coils.side_effect = [confirmation(config, v) for v in values]
    try:
        await state.apply_config(config)
        await pulse()
        assert [call.args[-1] for call in client.write_coils.await_args_list] == values
        assert state.pending_pulse_resets("panel") == []
    finally:
        await state.remove_config(config.id)
