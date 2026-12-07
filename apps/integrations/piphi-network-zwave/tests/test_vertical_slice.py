from __future__ import annotations

import asyncio
import json
import httpx
import pytest
from uuid import uuid4

from piphi_network_zwave import state as runtime_state
from piphi_network_zwave.main import app
from piphi_network_zwave.sidecar_client import SidecarError
from piphi_network_zwave.state import runtime
from piphi_network_zwave.schemas import DeviceConfig
from piphi_network_zwave.lifecycle import lifespan

from conftest import FakeSidecarClient

NODE_2 = f"zwave-{'b' * 64}-node-{'c' * 64}-endpoint-0"
NODE_5 = f"zwave-{'b' * 64}-node-{'d' * 64}-endpoint-0"


class RecoveringSidecarClient(FakeSidecarClient):
    failures_remaining = 1

    async def snapshot(self):
        if type(self).failures_remaining:
            type(self).failures_remaining -= 1
            raise SidecarError("temporarily unavailable")
        return await super().snapshot()


class GapSidecarClient(FakeSidecarClient):
    async def events(self, *, after: int, limit: int = 500):
        replay = await super().events(after=after, limit=limit)
        replay["gap"] = True
        replay["first_sequence"] = after + 2
        return replay


@pytest.mark.anyio
async def test_only_liveness_is_public_after_runtime_auth_is_bound() -> None:
    runtime.auth.update(container_id="owner-container", internal_token="owner-token")
    transport = httpx.ASGITransport(app=app)
    routes = [
        ("GET", "/diagnostics"), ("POST", "/discover"), ("GET", "/ui-config"),
        ("POST", "/config"), ("POST", "/config/sync"), ("POST", "/deconfigure"),
        ("POST", "/deconfigure/network"), ("GET", "/state"), ("GET", "/contract"),
        ("GET", "/entities"), ("GET", "/events"), ("POST", "/events/example"),
        ("POST", "/events/device/network/example"), ("POST", "/telemetry/example"),
        ("POST", "/telemetry/device/network/example"), ("POST", "/command"),
    ]
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            assert (await client.get("/health")).status_code == 200
            for method, path in routes:
                response = await client.request(method, path, json={} if method == "POST" else None)
                assert response.status_code == 401, f"{method} {path}: {response.text}"
            response = await client.get(
                "/contract",
                headers={
                    "X-Container-Id": "owner-container",
                    "X-PiPhi-Integration-Token": "owner-token",
                },
            )
            assert response.status_code == 200
    finally:
        runtime.auth.container_id = ""
        runtime.auth.internal_token = ""


@pytest.mark.anyio
async def test_snapshot_creates_real_metadata_negotiated_entities() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        try:
            response = await client.post(
                "/config", json={"id": "home-network", "alias": "Home Z-Wave"}
            )
            assert response.status_code == 200

            entities = (await client.get("/entities")).json()["entities"]
            kitchen = next(entity for entity in entities if entity["device_id"] == NODE_2)
            hall = next(entity for entity in entities if entity["device_id"] == NODE_5)

            assert kitchen["entity_type"] == "switch"
            assert {"switch_state", "power_w"} <= set(kitchen["capabilities"])
            assert "set_switch" in {command["id"] for command in kitchen["available_commands"]}
            assert kitchen["metadata"]["manufacturer_id"] == 900
            assert {
                value["identity_hash"] for value in kitchen["metadata"]["values"]
            } == {"1" * 64, "2" * 64, "3" * 64}
            assert {"temperature_c", "battery_percent"} <= set(hall["capabilities"])

            state = (await client.get("/state")).json()
            snapshot = state["entries"]["home-network"]["latest_state"]
            assert snapshot["connected"] is True
            assert snapshot["nodes"][NODE_2]["power_w"] == 46.7
            assert snapshot["nodes"][NODE_5]["temperature_c"] == 22.1

            discovery = (await client.post("/discover", json={})).json()["devices"]
            assert discovery[0]["network_id"] == "managed"
            assert discovery[0]["node_count"] == 2
        finally:
            await client.post("/deconfigure/home-network")


@pytest.mark.anyio
async def test_commands_require_the_bound_runtime_identity() -> None:
    runtime.auth.update(container_id="owner-container", internal_token="owner-token")
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            denied = await client.post(
                "/command",
                json={"command": "refresh", "target": {"config_id": "missing", "device_id": "missing"}},
            )
            assert denied.status_code == 401

            authorized = await client.post(
                "/command",
                headers={
                    "X-Container-Id": "owner-container",
                    "X-PiPhi-Integration-Token": "owner-token",
                    "X-PiPhi-Idempotency-Key": f"authorized-{uuid4()}",
                },
                json={"command": "refresh", "target": {"config_id": "missing", "device_id": "missing"}},
            )
            assert authorized.status_code == 200
            assert authorized.json()["status"] == "failed"
    finally:
        runtime.auth.container_id = ""
        runtime.auth.internal_token = ""


@pytest.mark.anyio
async def test_set_switch_resolves_only_advertised_writable_value() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        try:
            await client.post("/config", json={"id": "home-network"})
            response = await client.post(
                "/command",
                headers={"X-PiPhi-Idempotency-Key": f"switch-on-{uuid4()}"},
                json={
                    "contract_version": "automation.runtime.command.v1",
                    "command": "set_switch",
                    "target": {
                        "config_id": "home-network",
                        "device_id": NODE_2,
                    },
                    "params": {"value": True},
                    "capability": "action.set_switch",
                },
            )
            assert response.status_code == 200, response.text
            call = FakeSidecarClient.commands[-1]
            assert call["command"] == "set_value"
            assert call["params"] == {
                "node_id": 2,
                "value_id": {
                    "command_class": 37,
                    "endpoint": 0,
                    "property": "targetValue",
                },
                "value": True,
            }
            current = (await client.get("/state")).json()["entries"]["home-network"]
            assert (
                current["latest_state"]["nodes"][NODE_2]["switch_state"]
                is False
            )
        finally:
            await client.post("/deconfigure/home-network")


@pytest.mark.anyio
async def test_set_switch_fails_closed_for_non_switch_entity() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        try:
            await client.post("/config", json={"id": "home-network"})
            response = await client.post(
                "/command",
                headers={"X-PiPhi-Idempotency-Key": f"unsafe-switch-{uuid4()}"},
                json={
                    "command": "set_switch",
                    "target": {
                        "config_id": "home-network",
                        "device_id": NODE_5,
                    },
                    "params": {"value": True},
                },
            )
            assert response.status_code == 200
            body = response.json()
            assert body["status"] == "failed"
            assert body["error"] == "capability_is_not_writeable"
            assert not FakeSidecarClient.commands
        finally:
            await client.post("/deconfigure/home-network")


@pytest.mark.anyio
async def test_supervisor_recovers_after_initial_sidecar_unavailability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    RecoveringSidecarClient.reset()
    RecoveringSidecarClient.failures_remaining = 1
    monkeypatch.setattr(runtime_state, "client_factory", RecoveringSidecarClient)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        try:
            response = await client.post(
                "/config",
                json={
                    "id": "recovering-network",
                    "event_poll_interval_seconds": 0.25,
                },
            )
            assert response.status_code == 503
            response = await client.post(
                "/config",
                json={"id": "recovering-network", "event_poll_interval_seconds": 0.25},
            )
            assert response.status_code == 200
            await asyncio.sleep(0.05)
            current = (await client.get("/state")).json()["entries"]["recovering-network"]
            assert current["latest_state"]["connected"] is True
            assert RecoveringSidecarClient.snapshot_calls >= 1
        finally:
            await client.post("/deconfigure/recovering-network")


@pytest.mark.anyio
async def test_replay_gap_forces_snapshot_resynchronization_without_skipping_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    GapSidecarClient.reset()
    monkeypatch.setattr(runtime_state, "client_factory", GapSidecarClient)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        try:
            await client.post(
                "/config",
                json={"id": "gap-network", "event_poll_interval_seconds": 0.25},
            )
            await asyncio.sleep(0.05)
            assert GapSidecarClient.snapshot_calls >= 2
            event_types = {
                event["event_type"] for event in (await client.get("/events")).json()["events"]
            }
            assert "zwave.events.resynchronized" in event_types

            supervisor = runtime_state.supervisors["gap-network"]
            supervisor.cursor = 2
            supervisor.stream_id = "stream-test-1"
            await supervisor.sync_snapshot(reason="poll", advance_cursor=False)
            assert supervisor.cursor == 2
        finally:
            await client.post("/deconfigure/gap-network")


@pytest.mark.anyio
async def test_controller_identity_change_after_recovery_rejects_snapshot_and_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ChangedController(FakeSidecarClient):
        identity = "b" * 64

        async def snapshot(self):
            snapshot = await super().snapshot()
            snapshot["controller"]["controllerIdentityHash"] = self.identity
            return snapshot

    monkeypatch.setattr(runtime_state, "client_factory", ChangedController)
    config = DeviceConfig(id="identity-network")
    try:
        await runtime_state.apply_config(config)
        supervisor = runtime_state.supervisors["identity-network"]
        await supervisor.stop()
        original_models = list(runtime_state.node_models["identity-network"])
        saved = json.loads(runtime_state.CONFIG_STORE_PATH.read_text())
        persisted = next(
            item for item in saved if item["id"] == "identity-network"
        )
        assert persisted["expected_controller_identity_hash"] == "b" * 64
        ChangedController.identity = "e" * 64
        supervisor.record_failure(SidecarError("offline"))
        with pytest.raises(SidecarError, match="controller_identity_mismatch"):
            await supervisor.sync_snapshot(reason="sidecar_recovered")
        assert runtime_state.node_models["identity-network"] == original_models
        assert not supervisor.connected
        saved_state = runtime_state.registry.state_snapshots["identity-network"]["state"]
        assert saved_state["sidecar_status"] == "invalid"
        assert saved_state["controller"]["controllerIdentityHash"] == "b" * 64
        for command in ("set_switch", "reconnect_driver"):
            with pytest.raises(SidecarError, match="controller_identity_mismatch"):
                await runtime_state.execute_command(
                    config_id="identity-network",
                    device_id=NODE_2,
                    command=command,
                    args={"value": True},
                )
        assert not ChangedController.commands
        # Even the original controller cannot clear quarantine without reconfigure.
        ChangedController.identity = "b" * 64
        with pytest.raises(SidecarError, match="controller_identity_mismatch"):
            await supervisor.sync_snapshot(reason="sidecar_recovered")
        ChangedController.identity = "e" * 64
        with pytest.raises(ValueError, match="controller_configuration_unavailable"):
            await runtime_state.apply_config(
                config.model_copy(update={"expected_controller_identity_hash": "b" * 64})
            )
        assert runtime_state.supervisors["identity-network"] is supervisor
        assert supervisor.dependency_invalid
        await runtime_state.apply_config(config)
        assert runtime_state.supervisors["identity-network"].connected
    finally:
        await runtime_state.remove_config("identity-network")


@pytest.mark.anyio
async def test_persisted_config_startup_survives_sidecar_outage_and_recovers_without_reconfigure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    class OfflineSidecar(FakeSidecarClient):
        offline = True
        attempted = asyncio.Event()

        async def snapshot(self):
            if self.offline:
                self.attempted.set()
                raise SidecarError("offline")
            return await super().snapshot()

        async def events(self, **kwargs):
            if self.offline:
                raise SidecarError("offline")
            return await super().events(**kwargs)

    store = tmp_path / "configs.json"
    config = DeviceConfig(
        id="persisted-network",
        expected_controller_identity_hash="b" * 64,
        event_poll_interval_seconds=0.25,
    )
    store.write_text(json.dumps([config.model_dump()]))
    monkeypatch.setattr(runtime_state, "CONFIG_STORE_PATH", store)
    monkeypatch.setattr(runtime_state, "client_factory", OfflineSidecar)
    async with lifespan(app):
        supervisor = runtime_state.supervisors["persisted-network"]
        assert runtime_state.registry.get("persisted-network") is not None
        assert not supervisor.connected
        assert supervisor._task is not None
        async with asyncio.timeout(2):
            await OfflineSidecar.attempted.wait()
        assert not supervisor.connected
        OfflineSidecar.offline = False
        async with asyncio.timeout(4):
            while not supervisor.connected:
                await asyncio.sleep(0.01)
        assert runtime_state.entities_for_config("persisted-network")
    assert not runtime_state.supervisors
    await runtime_state.remove_config("persisted-network")


@pytest.mark.anyio
@pytest.mark.parametrize(
    "stored",
    [
        "{",
        "{}",
        '[{"id":"valid"}, null]',
        '[{"id":"valid"}, {"id":"bad","network_id":"unmanaged"}]',
        '[{"id":"duplicate"}, {"id":"duplicate"}]',
    ],
)
async def test_corrupt_persisted_config_fails_closed_before_activation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    stored: str,
) -> None:
    store = tmp_path / "configs.json"
    store.write_text(stored)
    monkeypatch.setattr(runtime_state, "CONFIG_STORE_PATH", store)
    before_ids = runtime_state.registry.ids()
    with pytest.raises((RuntimeError, ValueError)):
        await runtime_state.restore_persisted_configs()
    assert runtime_state.registry.ids() == before_ids
    assert not runtime_state.supervisors


@pytest.mark.anyio
async def test_command_revalidates_controller_identity_before_sidecar_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ChangedController(FakeSidecarClient):
        changed = False

        async def snapshot(self):
            snapshot = await super().snapshot()
            if self.changed:
                snapshot["controller"]["controllerIdentityHash"] = "e" * 64
            return snapshot

    monkeypatch.setattr(runtime_state, "client_factory", ChangedController)
    try:
        await runtime_state.apply_config(DeviceConfig(id="command-network"))
        await runtime_state.supervisors["command-network"].stop()
        ChangedController.changed = True
        with pytest.raises(SidecarError, match="controller_identity_mismatch"):
            await runtime_state.execute_command(
                config_id="command-network",
                device_id=NODE_2,
                command="set_switch",
                args={"value": True},
            )
        assert not ChangedController.commands
    finally:
        await runtime_state.remove_config("command-network")


@pytest.mark.anyio
async def test_replay_from_replacement_controller_is_not_published(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ReplayFromReplacement(FakeSidecarClient):
        changed = False

        async def snapshot(self):
            snapshot = await super().snapshot()
            if self.changed:
                snapshot["controller"]["controllerIdentityHash"] = "e" * 64
            return snapshot

        async def events(self, **kwargs):
            replay = await super().events(**kwargs)
            replay["events"] = [
                {"sequence": 5, "event_type": "replacement_controller_event"}
            ]
            replay["next_cursor"] = 5
            return replay

    monkeypatch.setattr(runtime_state, "client_factory", ReplayFromReplacement)
    try:
        await runtime_state.apply_config(DeviceConfig(id="replay-network"))
        supervisor = runtime_state.supervisors["replay-network"]
        ReplayFromReplacement.changed = True
        async with asyncio.timeout(2):
            while not supervisor.dependency_invalid:
                await asyncio.sleep(0.01)
        assert not any(
            event["event_type"] == "replacement_controller_event"
            for event in runtime_state.registry.recent_events
        )
        assert supervisor.cursor == 4
    finally:
        await runtime_state.remove_config("replay-network")


@pytest.mark.anyio
@pytest.mark.parametrize("identity", [None, "", "invalid-hash"])
async def test_missing_controller_identity_during_recovery_preserves_pin_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
    identity,
) -> None:
    class RecoveringController(FakeSidecarClient):
        recovering = False
        attempted = asyncio.Event()

        async def snapshot(self):
            snapshot = await super().snapshot()
            if self.recovering:
                self.attempted.set()
                snapshot["controller"] = {
                    "lifecycle": "recovering",
                    "driverReady": False,
                    "controllerReady": False,
                }
                if identity is not None:
                    snapshot["controller"]["controllerIdentityHash"] = identity
                snapshot["nodes"] = []
            return snapshot

    monkeypatch.setattr(runtime_state, "client_factory", RecoveringController)
    try:
        await runtime_state.apply_config(DeviceConfig(id="recover-identity"))
        supervisor = runtime_state.supervisors["recover-identity"]
        await supervisor.stop()
        saved = runtime_state.CONFIG_STORE_PATH.read_bytes()
        models = list(runtime_state.node_models["recover-identity"])
        RecoveringController.recovering = True
        with pytest.raises(SidecarError, match="controller_dependency_not_ready"):
            await supervisor.sync_snapshot(reason="sidecar_recovered")
        assert not supervisor.dependency_invalid
        assert not supervisor.connected
        assert supervisor.controller_identity_hash == "b" * 64
        assert runtime_state.node_models["recover-identity"] == models
        assert runtime_state.registry.state_snapshots["recover-identity"]["state"][
            "sidecar_status"
        ] == "unavailable"
        for command in ("set_switch", "reconnect_driver"):
            with pytest.raises(SidecarError, match="controller_dependency_not_ready"):
                await runtime_state.execute_command(
                    config_id="recover-identity",
                    device_id=NODE_2,
                    command=command,
                    args={"value": True},
                )
        assert not RecoveringController.commands
        RecoveringController.attempted.clear()
        supervisor.start()
        async with asyncio.timeout(2):
            await RecoveringController.attempted.wait()
        RecoveringController.recovering = False
        async with asyncio.timeout(4):
            while not supervisor.connected:
                await asyncio.sleep(0.01)
        assert runtime_state.supervisors["recover-identity"] is supervisor
        assert supervisor.controller_identity_hash == "b" * 64
        assert runtime_state.CONFIG_STORE_PATH.read_bytes() == saved
    finally:
        await runtime_state.remove_config("recover-identity")


@pytest.mark.anyio
@pytest.mark.parametrize("expected_identity", [None, "b" * 64])
async def test_first_configuration_without_controller_identity_does_not_persist(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    expected_identity,
) -> None:
    class MissingIdentityController(FakeSidecarClient):
        async def snapshot(self):
            snapshot = await super().snapshot()
            snapshot["controller"] = {"lifecycle": "recovering"}
            return snapshot

    store = tmp_path / "configs.json"
    monkeypatch.setattr(runtime_state, "CONFIG_STORE_PATH", store)
    monkeypatch.setattr(runtime_state, "client_factory", MissingIdentityController)
    with pytest.raises(ValueError, match="controller_configuration_unavailable"):
        await runtime_state.apply_config(
            DeviceConfig(id="unbound", expected_controller_identity_hash=expected_identity)
        )
    assert not store.exists()
    assert runtime_state.registry.get("unbound") is None
    assert "unbound" not in runtime_state.supervisors


@pytest.mark.anyio
async def test_reconnect_remains_available_with_known_identity_but_driver_not_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class DegradedController(FakeSidecarClient):
        degraded = False

        async def snapshot(self):
            snapshot = await super().snapshot()
            if self.degraded:
                snapshot["controller"]["lifecycle"] = "degraded"
            return snapshot

    monkeypatch.setattr(runtime_state, "client_factory", DegradedController)
    try:
        await runtime_state.apply_config(DeviceConfig(id="degraded-identity"))
        await runtime_state.supervisors["degraded-identity"].stop()
        DegradedController.degraded = True
        with pytest.raises(SidecarError, match="controller_dependency_not_ready"):
            await runtime_state.execute_command(
                config_id="degraded-identity",
                device_id=NODE_2,
                command="set_switch",
                args={"value": True},
            )
        assert not DegradedController.commands
        await runtime_state.execute_command(
            config_id="degraded-identity",
            device_id=NODE_2,
            command="reconnect_driver",
            args={},
        )
        assert [call["command"] for call in DegradedController.commands] == [
            "reconnect_driver"
        ]
    finally:
        await runtime_state.remove_config("degraded-identity")
