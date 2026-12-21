from __future__ import annotations

from typing import Any

import httpx
import pytest

from piphi_network_modbus import state
from piphi_network_modbus.main import app
from piphi_network_modbus.schemas import DeviceConfig
from piphi_network_modbus.sidecar_client import SidecarError
from piphi_network_modbus.state import runtime

pytestmark = pytest.mark.usefixtures("core_headers")


class FakeSidecarClient:
    def __init__(self) -> None:
        self.config: dict[str, Any] = {}
        self.value: float = 21.5
        self.calls: list[tuple[str, Any]] = []
        self.stream_id = "stream-1"
        self.events_payload: dict[str, Any] = {
            "events": [],
            "next_cursor": 0,
            "stream_id": self.stream_id,
            "gap": False,
            "dropped": 0,
        }

    async def configure(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.config = payload
        self.calls.append(("configure", payload))
        return {"status": "configured", "config_id": payload.get("config_id") or payload["id"]}

    async def deconfigure(self, config_id: str) -> dict[str, Any]:
        self.calls.append(("deconfigure", config_id))
        self.config = {}
        return {"ok": True}

    async def snapshot(self, config_id: str) -> dict[str, Any]:
        self.calls.append(("snapshot", config_id))
        return {
            "schema_version": "piphi.modbus.snapshot.v1",
            "config_id": config_id,
            "connected": True,
            "port_open": True,
            "responsive_unit_ids": [1],
            "profile_id": "acme.meter",
            "profile_version": "1.0.0",
            "profile_hash": "abc123",
            "queue_depth": 0,
            "queue_capacity": 100,
            "last_error_code": None,
            "stream_id": self.stream_id,
            "latest_sequence": 0,
            "dropped_event_count": 0,
            "points": [
                {
                    "id": "temperature",
                    "name": "Temperature",
                    "unit_id": 1,
                    "area": "holding_register",
                    "address": 10,
                    "data_type": "int16",
                    "byte_order": "ABCD",
                    "unit": "°C",
                    "writable": True,
                    "minimum": -40,
                    "maximum": 125,
                    "value": self.value,
                    "quality": "good",
                    "updated_at": "2026-11-13T00:00:00Z",
                }
            ],
        }

    async def refresh(self, config_id: str, point_id: str | None = None) -> dict[str, Any]:
        self.calls.append(("refresh", (config_id, point_id)))
        return await self.snapshot(config_id)

    async def events(self, config_id: str, *, after: int, limit: int = 500) -> dict[str, Any]:
        self.calls.append(("events", (config_id, after, limit)))
        return self.events_payload

    async def write(self, config_id: str, point_id: str, value: Any) -> dict[str, Any]:
        self.calls.append(("write", (config_id, point_id, value)))
        self.value = float(value)
        return {"ok": True, "value": self.value}

    async def write_coils(
        self, config_id: str, point_ids: list[str], values: list[bool]
    ) -> dict[str, Any]:
        self.calls.append(("write_coils", (config_id, point_ids, values)))
        return {"ok": True, "point_ids": point_ids, "values": values}


def rtu_config(config_id: str = "rtu-parent") -> DeviceConfig:
    return DeviceConfig.model_validate(
        {
            "id": config_id,
            "host": "modbus-rtu-sidecar",
            "transport": "rtu_sidecar",
            "writes_enabled": True,
            "serial_port": "/dev/serial/by-id/private",
            "profile_id": "acme.meter",
            "profile_version": "1.0.0",
            "points": [
                {
                    "id": "temperature",
                    "name": "Temperature",
                    "unit_id": 1,
                    "address": 10,
                    "data_type": "int16",
                    "unit": "°C",
                    "scale": 0.1,
                    "writable": True,
                    "minimum": -40,
                    "maximum": 125,
                }
            ],
        }
    )


def rtu_composite_config(config_id: str = "rtu-composite") -> DeviceConfig:
    payload = rtu_config(config_id).model_dump()
    payload["composites"] = [
        {
            "id": "thermostat",
            "name": "Thermostat",
            "entity_type": "climate",
            "state_points": {"target_temperature_c": "temperature"},
            "commands": {
                "set_temperature": {
                    "point_id": "temperature",
                    "argument": "temperature_c",
                }
            },
        }
    ]
    return DeviceConfig.model_validate(payload)


@pytest.mark.anyio
async def test_snapshot_retries_inactive_removal(monkeypatch, core_headers):
    client = FakeSidecarClient()
    monkeypatch.setattr(state, "sidecar_client_factory", lambda: client)
    config = rtu_config("sync-remove")
    await state.apply_config(config)
    old = state.registry.get(config.id)
    snapshot = {"container_id": core_headers["X-Container-Id"], "configs": []}
    monkeypatch.setattr(state.config_sync.process_state, "current_generation", 5)
    original = client.deconfigure

    async def offline(key):
        raise SidecarError("private failure")

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test", headers=core_headers) as core:
            monkeypatch.setattr(client, "deconfigure", offline)
            for _ in range(2):
                result = await core.post("/config/sync", json=snapshot)
                assert result.status_code == 503 and "private" not in result.text
                assert state.registry.get(config.id) is None
            stale = await core.post("/config/sync", json={**snapshot, "generation": 4})
            assert stale.json()["status"] == "stale_ignored"
            assert config.id not in stale.json()["active_config_ids"]
            with pytest.raises(state.TargetConflict):
                await state.sync_sidecar_entry(old, client)
            assert config.id not in state.point_models
            monkeypatch.setattr(client, "deconfigure", original)
            result = await core.post("/config/sync", json=snapshot)
            assert result.status_code == 200 and result.json()["removed"] == [config.id]
            assert not client.config
    finally:
        monkeypatch.setattr(client, "deconfigure", original)
        await state.remove_config(config.id)


def test_parent_rejects_overlapping_profile_points() -> None:
    payload = rtu_config().model_dump()
    payload["points"].append(
        {
            "id": "duplicate_range",
            "name": "Duplicate range",
            "unit_id": 1,
            "address": 10,
            "data_type": "uint16",
        }
    )
    with pytest.raises(ValueError, match="address ranges must not overlap"):
        DeviceConfig.model_validate(payload)


@pytest.mark.anyio
async def test_telemetry_during_target_change_returns_conflict(monkeypatch, core_headers):
    client = FakeSidecarClient()
    monkeypatch.setattr(state, "sidecar_client_factory", lambda: client)
    config = rtu_config("busy-target")
    await state.apply_config(config)
    try:
        client.calls.clear()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://parent", headers=core_headers,
        ) as http:
            with state._exclusive_target(config.id):
                response = await http.post("/telemetry/device/busy-target/example")
            assert response.status_code == 409
            assert not client.calls
    finally:
        await state.remove_config(config.id)


@pytest.mark.anyio
async def test_recovery_excludes_reconfiguration_and_rejects_stale_entry(monkeypatch):
    client = FakeSidecarClient()
    monkeypatch.setattr(state, "sidecar_client_factory", lambda: client)
    config = rtu_config("recover-exclusive")
    await state.apply_config(config)
    entry = state.registry.get(config.id)
    original_configure = client.configure

    async def offline(_config_id):
        raise SidecarError("offline")

    async def recover(payload):
        with pytest.raises(ValueError, match="modbus_target_busy"):
            await state.remove_config(config.id)
        return await original_configure(payload)

    monkeypatch.setattr(client, "refresh", offline)
    monkeypatch.setattr(client, "configure", recover)
    try:
        with pytest.raises(ValueError, match="stale"):
            await state.refresh_entry(dict(entry))
        with state._exclusive_target(config.id):
            with pytest.raises(ValueError, match="modbus_target_busy"):
                await state.refresh_entry(entry)
        assert [name for name, _ in client.calls].count("configure") == 1
        assert (await state.refresh_entry(entry))["connected"]
        assert [name for name, _ in client.calls].count("configure") == 2
    finally:
        await state.remove_config(config.id)


@pytest.mark.anyio
async def test_recovery_rechecks_registry_after_failed_refresh(monkeypatch):
    client = FakeSidecarClient()
    monkeypatch.setattr(state, "sidecar_client_factory", lambda: client)
    config = rtu_config("recover-stale")
    await state.apply_config(config)
    entry = state.registry.get(config.id)

    async def replaced(_config_id):
        state.registry.set(config.id, dict(entry))
        raise SidecarError("offline")

    monkeypatch.setattr(client, "refresh", replaced)
    try:
        with pytest.raises(ValueError, match="stale"):
            await state.refresh_entry(entry)
        assert [name for name, _ in client.calls].count("configure") == 1
    finally:
        await state.remove_config(config.id)


@pytest.mark.anyio
async def test_parent_configures_sidecar_and_creates_metadata_entity(
    monkeypatch: pytest.MonkeyPatch,
    core_headers,
) -> None:
    client = FakeSidecarClient()
    monkeypatch.setattr(state, "sidecar_client_factory", lambda: client)
    await state.apply_config(rtu_config())
    transport = httpx.ASGITransport(app=app)
    try:
        assert client.config["registers"][0]["id"] == "temperature"
        assert "points" not in client.config
        async with httpx.AsyncClient(transport=transport, base_url="http://parent", headers=core_headers) as http:
            entities = (await http.get("/entities")).json()["entities"]
        entity = next(item for item in entities if item["id"] == "rtu-parent:temperature")
        assert entity["entity_type"] == "number"
        assert entity["state"]["point_value"] == pytest.approx(21.5)
        assert entity["state"]["quality"] == "good"
        assert entity["metadata"]["writable"] is True
        assert {item["id"] for item in entity["available_commands"]} == {
            "refresh",
            "set_value",
        }
    finally:
        await state.remove_config("rtu-parent")


@pytest.mark.anyio
async def test_writes_are_hidden_and_blocked_until_independently_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeSidecarClient()
    monkeypatch.setattr(state, "sidecar_client_factory", lambda: client)
    config = rtu_config("monitoring-only").model_copy(update={"writes_enabled": False})
    await state.apply_config(config)
    try:
        entity = next(item for item in state.all_entities() if item["id"] == "monitoring-only:temperature")
        assert entity["entity_type"] == "sensor"
        assert "set_value" not in entity["capabilities"]
        with pytest.raises(ValueError, match="writes_disabled"):
            await state.execute_sidecar_command(
                config_id="monitoring-only",
                device_id="monitoring-only:temperature",
                command="set_value",
                args={"value": 22},
            )
    finally:
        await state.remove_config("monitoring-only")


@pytest.mark.anyio
async def test_parent_write_uses_only_resolved_profile_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeSidecarClient()
    monkeypatch.setattr(state, "sidecar_client_factory", lambda: client)
    await state.apply_config(rtu_config("write-parent"))
    try:
        await state.execute_sidecar_command(
            config_id="write-parent",
            device_id="write-parent:temperature",
            command="set_value",
            args={"value": 22.0, "address": 999, "unit_id": 247},
        )
        assert ("write", ("write-parent", "temperature", 22.0)) in client.calls
        assert state.point_models["write-parent"][0]["state"]["point_value"] == 22.0
        with pytest.raises(ValueError, match="unknown_modbus_point"):
            await state.execute_sidecar_command(
                config_id="write-parent",
                device_id="write-parent:unknown",
                command="set_value",
                args={"value": 1},
            )
    finally:
        await state.remove_config("write-parent")


@pytest.mark.anyio
async def test_parent_routes_composite_command_through_sidecar_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeSidecarClient()
    monkeypatch.setattr(state, "sidecar_client_factory", lambda: client)
    await state.apply_config(rtu_composite_config())
    try:
        assert "composites" not in client.config
        entity = next(
            item
            for item in state.all_entities()
            if item["id"] == "rtu-composite:thermostat"
        )
        assert entity["entity_type"] == "climate"
        assert entity["state"]["target_temperature_c"] == 21.5
        await state.execute_sidecar_command(
            config_id="rtu-composite",
            device_id="rtu-composite:thermostat",
            command="set_temperature",
            args={"temperature_c": 24.0, "point_id": "caller-override"},
        )
        assert ("write", ("rtu-composite", "temperature", 24.0)) in client.calls
    finally:
        await state.remove_config("rtu-composite")


@pytest.mark.anyio
async def test_parent_routes_profile_coil_command_without_transport_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeSidecarClient()
    monkeypatch.setattr(state, "sidecar_client_factory", lambda: client)
    payload = rtu_config("rtu-coils").model_dump()
    payload["points"] = [
        {"id": f"relay_{index}", "name": f"Relay {index}", "unit_id": 1, "area": "coil", "address": index, "data_type": "bool", "writable": True}
        for index in range(2)
    ]
    payload["coil_commands"] = [
        {"id": "both_on", "name": "Both on", "point_ids": ["relay_0", "relay_1"], "values": [True, True], "idempotency": "idempotent"}
    ]
    await state.apply_config(DeviceConfig.model_validate(payload))
    try:
        await state.execute_sidecar_command(
            config_id="rtu-coils",
            device_id="rtu-coils",
            command="run_coil_command",
            args={"command_id": "both_on", "address": 999, "values": [False]},
        )
        assert (
            "write_coils",
            ("rtu-coils", ["relay_0", "relay_1"], [True, True]),
        ) in client.calls
        assert "coil_commands" not in client.config
    finally:
        await state.remove_config("rtu-coils")


def test_ascii_sidecar_payload_compiles_serial_mode() -> None:
    payload = rtu_config("ascii-profile").model_dump()
    payload["transport"] = "ascii_sidecar"
    payload["data_bits"] = 7
    payload["parity"] = "E"
    config = DeviceConfig.model_validate(payload)
    compiled = state.sidecar_config_payload(config)
    assert compiled["serial_mode"] == "ascii"
    assert compiled["data_bits"] == 7
    assert compiled["parity"] == "E"
    assert "transport" not in compiled


@pytest.mark.anyio
async def test_parent_replays_events_and_resynchronizes_after_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeSidecarClient()
    monkeypatch.setattr(state, "sidecar_client_factory", lambda: client)
    await state.apply_config(rtu_config("replay-parent"))
    entry = state.registry.get("replay-parent")
    assert entry is not None
    try:
        client.events_payload = {
            "events": [
                {
                    "sequence": 1,
                    "event_type": "point.changed",
                    "payload": {"point_id": "temperature", "value": 22.0},
                }
            ],
            "next_cursor": 1,
            "stream_id": "stream-1",
            "gap": False,
            "dropped": 0,
        }
        await state.replay_sidecar_events(entry, client)
        assert state.sidecar_replay["replay-parent"]["cursor"] == 1
        assert any(
            event["event_type"] == "point.changed"
            for event in state.registry.recent_events
        )

        client.stream_id = "stream-2"
        client.events_payload = {
            "events": [],
            "next_cursor": 0,
            "stream_id": "stream-2",
            "gap": False,
            "dropped": 0,
        }
        await state.replay_sidecar_events(entry, client)
        assert state.sidecar_replay["replay-parent"]["stream_id"] == "stream-2"
        assert any(
            event["event_type"] == "modbus.events.resynchronized"
            and event["payload"]["reason"] == "sidecar_restart"
            for event in state.registry.recent_events
        )
    finally:
        await state.remove_config("replay-parent")


@pytest.mark.anyio
async def test_production_mutations_fail_closed_without_runtime_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PIPHI_ENV", "production")
    monkeypatch.delenv("PIPHI_CONTAINER_ID")
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
    runtime.auth.container_id = ""
    runtime.auth.internal_token = ""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://parent") as client:
        command = await client.post(
            "/command", json={"command": "refresh", "target": {"config_id": "missing"}}
        )
        deconfigure = await client.post("/deconfigure/missing")
    assert command.status_code == 503
    assert deconfigure.status_code == 503
