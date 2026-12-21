import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from mqtt_peer import DeterministicMqttModule, SimulatedMessage

from piphi_network_zigbee2mqtt import commissioning, lifecycle, state
from piphi_network_zigbee2mqtt.bridge_models import (
    ApplyBridgeRequest,
    MqttCheckResponse,
    MqttSettings,
    NetworkRestoreRequest,
    PermitJoinResponse,
    SidecarStore,
    SupervisorRequest,
    SupervisorResponse,
)
from piphi_network_zigbee2mqtt.coordinator_claims import (
    CoordinatorClaimStore,
    stable_coordinator_identity,
)
from piphi_network_zigbee2mqtt.mqtt_gateway import ManagedMqttGateway
from piphi_network_zigbee2mqtt.routes import bridge
from piphi_network_zigbee2mqtt.schemas import DeviceConfig
from piphi_network_zigbee2mqtt.zigbee2mqtt_mqtt import Zigbee2MqttMqttClient

pytestmark = pytest.mark.anyio


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPHI_ZIGBEE2MQTT_ALLOWED_DATA_ROOTS", str(tmp_path))
    store = SidecarStore()
    claims = CoordinatorClaimStore(tmp_path / "claims")
    peer = DeterministicMqttModule()
    gateway = ManagedMqttGateway(mqtt_module=peer)
    controller = commissioning.PermitJoinController(tmp_path / "permit.json")
    monkeypatch.setattr(commissioning, "permit_join_controller", controller)
    monkeypatch.setattr(lifecycle, "permit_join_controller", controller)
    for module in (state, bridge, lifecycle):
        monkeypatch.setattr(module, "claim_store", claims)
        monkeypatch.setattr(module, "sidecar_store", store)
        monkeypatch.setattr(module, "mqtt_gateway", gateway)
    for module in (state, bridge):
        monkeypatch.setattr(module, "probe_coordinator", lambda port: SimpleNamespace(
            available=True, exclusive_verified=True))
    cfg = DeviceConfig(id="provider-a", coordinator_identity="usb:a", serial_port="/dev/test",
                       mqtt_server="mqtt://one.invalid", data_path=str(tmp_path))
    yield SimpleNamespace(store=store, claims=claims, peer=peer, gateway=gateway, cfg=cfg,
                          controller=controller, path=tmp_path / "configuration.yaml")
    gateway.stop()
    for key in ("provider-a", "provider-b"):
        state.registry.remove(key)


async def test_deconfigure_closes_active_window_and_revokes_gateway_without_releasing(lab, monkeypatch):
    calls = []

    async def permit(self, *, value, time, device, dry_run):
        calls.append((self.mqtt.server, value, device))
        return PermitJoinResponse(ok=True, status="ok", value=value, time=time, device=device,
                                  server=self.mqtt.server, base_topic="zigbee2mqtt",
                                  request_topic="request", response_topic="response")

    monkeypatch.setattr(Zigbee2MqttMqttClient, "permit_join", permit)
    await state.apply_config(lab.cfg)
    identity = lab.store.coordinator_identity
    mqtt = lab.store.current_config.mqtt
    lab.store.last_permit_join = await lab.controller.execute(
        operation_id="window-1", mqtt=mqtt, value=True, duration=30, device="coordinator",
        call=Zigbee2MqttMqttClient(mqtt=mqtt).permit_join,
    )
    lab.peer.broker.emit("zigbee2mqtt/kitchen", {"secret": "old"})
    assert await state.remove_config(lab.cfg.id)
    assert calls == [(mqtt.server, True, "coordinator"), (mqtt.server, False, "coordinator")]
    assert not lab.controller.state_path.exists()
    assert not lab.peer.broker.clients
    assert lab.gateway.base_topic is None and not lab.gateway.snapshot()["journal_size"]
    assert lab.store.snapshot() == SidecarStore().snapshot()
    assert lab.claims.get(identity) is not None
    assert not await state.remove_config(lab.cfg.id)


@pytest.mark.parametrize("identity", ["usb:a", "usb:b"])
async def test_stale_config_removal_cannot_revoke_new_binding(lab, identity):
    await state.apply_config(lab.cfg)
    first = lab.store.coordinator_identity
    await state.apply_config(lab.cfg.model_copy(update={"id": "provider-b",
                                                       "coordinator_identity": identity}))
    active = lab.store.coordinator_identity
    assert await state.remove_config(lab.cfg.id)
    assert lab.store.coordinator_identity == active
    assert lab.claims.get(first) and lab.claims.get(active)
    assert lab.gateway.status == "running"


async def test_stale_callbacks_cannot_cross_rebind_or_revocation(lab):
    gateway = lab.gateway
    gateway.configure(MqttSettings(server="mqtt://one.invalid"))
    old, = lab.peer.broker.clients
    lab.peer.broker.emit("zigbee2mqtt/kitchen", {"old": True})
    gateway.configure(MqttSettings(server="mqtt://two.invalid"))
    assert not gateway.messages(["zigbee2mqtt/kitchen"])
    for stopped in (False, True):
        if stopped:
            gateway.stop()
        before = gateway.snapshot()
        old.on_message(old, None, SimulatedMessage("zigbee2mqtt/bridge/state", b'"online"'))
        old.on_connect(old, None, None, 1)
        old.on_disconnect(old, None, None, 1)
        assert gateway.snapshot() == before


@pytest.mark.parametrize("dry_run", [True, False])
async def test_core_managed_stop_is_not_confirmation(lab, dry_run):
    await state.apply_config(lab.cfg)
    identity = lab.store.coordinator_identity
    await bridge.supervisor_stop(SupervisorRequest(mode="docker", dry_run=dry_run))
    assert lab.claims.get(identity) is not None
    assert lab.store.coordinator_identity == identity


async def test_provider_shutdown_does_not_stop_coordinator(lab, monkeypatch):
    @asynccontextmanager
    async def offline(*args, **kwargs):
        yield

    monkeypatch.setattr(lifecycle, "runtime_lifespan", offline)
    async with lifecycle.lifespan(None):
        await state.apply_config(lab.cfg)
        identity = lab.store.coordinator_identity
    assert lab.claims.get(identity) is not None
    assert lab.gateway.base_topic is None


async def test_invalid_config_never_acquires_claim(lab):
    with pytest.raises((ValueError, HTTPException)):
        await state.apply_config(lab.cfg.model_copy(update={"mqtt_base_topic": "///"}))
    assert lab.claims.get(stable_coordinator_identity("usb:a")) is None


async def test_failed_gateway_rebind_restores_previous_binding_and_config(lab, monkeypatch):
    await state.apply_config(lab.cfg)
    previous = lab.store.current_config
    original = lab.path.read_bytes()
    identity = lab.store.coordinator_identity
    configure = lab.gateway.configure

    def fail(settings):
        if settings.server == "mqtt://two.invalid":
            lab.gateway.stop()
            raise RuntimeError("setup failed")
        configure(settings)

    monkeypatch.setattr(lab.gateway, "configure", fail)
    with pytest.raises((RuntimeError, HTTPException)):
        await state.apply_config(lab.cfg.model_copy(update={
            "mqtt_server": "mqtt://two.invalid", "coordinator_identity": "usb:b",
        }))
    assert lab.path.read_bytes() == original
    assert lab.store.current_config == previous and lab.gateway.status == "running"
    assert lab.claims.get(identity) and not lab.claims.get(stable_coordinator_identity("usb:b"))


@pytest.mark.parametrize("changed", [True, False])
async def test_failed_bridge_check_keeps_previous_claim_and_bytes(lab, monkeypatch, changed):
    await state.apply_config(lab.cfg)
    identity = lab.store.coordinator_identity
    original = lab.path.read_bytes()
    previous = lab.store.current_config

    async def fail(*args, **kwargs):
        return MqttCheckResponse(ok=False, server="mqtt://test", host="test",
                                 port=1883, status="unreachable")

    monkeypatch.setattr(bridge, "check_mqtt_tcp", fail)
    request = ApplyBridgeRequest(
        config=previous.model_copy(update={"frontend_enabled": False}) if changed else previous,
        coordinator_identity="usb:a", restart_policy="never", mqtt_check={},
    )
    result = await bridge.apply_bridge(request)
    assert not result.ok and result.rolled_back == changed
    assert lab.path.read_bytes() == original
    assert lab.claims.get(identity) and lab.store.current_config == previous


async def test_cancelled_apply_rolls_back_only_provisional_claim(lab, monkeypatch):
    await state.apply_config(lab.cfg)
    identity = lab.store.coordinator_identity
    original = lab.path.read_bytes()

    async def cancel(*args, **kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(bridge, "check_mqtt_tcp", cancel)
    with pytest.raises(asyncio.CancelledError):
        await bridge.apply_bridge(ApplyBridgeRequest(
            config=lab.store.current_config.model_copy(update={"frontend_enabled": False}),
            coordinator_identity="usb:b", restart_policy="never", mqtt_check={},
        ))
    assert lab.path.read_bytes() == original
    assert lab.claims.get(identity) and not lab.claims.get(stable_coordinator_identity("usb:b"))


async def test_restore_conflict_never_releases_same_owner_without_generation(lab):
    identity = stable_coordinator_identity("usb:a")
    prior = lab.claims.claim(identity, state.claim_owner_id())
    with pytest.raises(HTTPException) as conflict:
        await bridge.network_restore(NetworkRestoreRequest(
            data_path=lab.cfg.data_path, backup_path="unused", backup_sha256="unused",
            adapter_family="ember", coordinator_identity="usb:a", coordinator_port="/dev/test",
            confirm_restore=True,
        ))
    assert conflict.value.status_code == 409
    assert lab.claims.get(identity) == prior


async def test_other_owner_cannot_revoke_live_binding(lab, monkeypatch):
    await state.apply_config(lab.cfg)
    monkeypatch.setenv("PIPHI_CORE_RUNTIME_ID", "another-owner")
    with pytest.raises(HTTPException) as conflict:
        await state.remove_config(lab.cfg.id)
    assert conflict.value.status_code == 409
    assert lab.gateway.status == "running" and state.registry.get(lab.cfg.id)


async def test_real_restart_attempt_retains_claim_even_if_check_raises(lab, monkeypatch):
    async def restart(*args):
        return SupervisorResponse(mode="pm2", action="restart", ok=True, status="online")

    async def fail(*args, **kwargs):
        raise OSError("connection failed")

    monkeypatch.setattr(bridge, "supervise", restart)
    monkeypatch.setattr(bridge, "check_mqtt_tcp", fail)
    with pytest.raises(HTTPException):
        await bridge.apply_bridge(ApplyBridgeRequest(
            config={"runtime": "native", "serial": {"port": "/dev/test"},
                    "data_path": lab.cfg.data_path},
            coordinator_identity="usb:a", restart_policy="always",
            supervisor={"mode": "pm2", "pm2": {"working_dir": "/opt/zigbee2mqtt"}},
        ))
    assert not lab.path.exists() and lab.store.current_config is None
    assert lab.claims.get(stable_coordinator_identity("usb:a"))


async def test_dry_run_does_not_disable_real_close_timer_or_erase_pending_close(lab):
    calls = []
    mqtt = MqttSettings()

    async def call(*, value, time, device, dry_run):
        calls.append((value, dry_run))
        return PermitJoinResponse(ok=True, status="ok", value=value, time=time, device=device,
                                  server=mqtt.server, base_topic=mqtt.base_topic,
                                  request_topic="request", response_topic="response")

    for value, dry_run in [(True, False), (True, True), (False, True)]:
        await lab.controller.execute(operation_id=f"{value}-{dry_run}", mqtt=mqtt, value=value,
                                     duration=30, device="coordinator", call=call, dry_run=dry_run)
    await lab.controller.close(mqtt, call)
    assert calls[-1] == (False, False)


async def test_gateway_offline_does_not_commit_a_connected_config(lab):
    lab.peer.broker.online = False
    with pytest.raises(HTTPException):
        await state.apply_config(lab.cfg)
    assert lab.gateway.base_topic is None and not lab.path.exists()
    assert lab.store.current_config is None and state.registry.get(lab.cfg.id) is None
    assert not lab.claims.get(stable_coordinator_identity("usb:a"))


@pytest.mark.parametrize("dry_run,ok", [(True, True), (False, False), (False, True)])
async def test_native_stop_requires_successful_execution(lab, monkeypatch, dry_run, ok):
    async def stop(action, request):
        return SupervisorResponse(mode="pm2", action=action, ok=ok, status="stopped")

    monkeypatch.setattr(bridge, "supervise", stop)
    await bridge.apply_bridge(ApplyBridgeRequest(
        config={"runtime": "native", "serial": {"port": "/dev/test"},
                "data_path": lab.cfg.data_path},
        coordinator_identity="usb:a", restart_policy="never", mqtt_check=None,
    ))
    identity = lab.store.coordinator_identity
    await bridge.supervisor_stop(SupervisorRequest(
        mode="pm2", pm2={"working_dir": "/opt/zigbee2mqtt"}, dry_run=dry_run,
    ))
    assert (lab.claims.get(identity) is None) == (ok and not dry_run)


async def test_unacknowledged_close_revokes_locally_but_preserves_recovery(lab, monkeypatch):
    async def permit(self, *, value, time, device, dry_run):
        return PermitJoinResponse(ok=value, status="ok" if value else "error", value=value,
                                  time=time, device=device, server=self.mqtt.server,
                                  base_topic=self.mqtt.base_topic, request_topic="request",
                                  response_topic="response")

    monkeypatch.setattr(Zigbee2MqttMqttClient, "permit_join", permit)
    await state.apply_config(lab.cfg)
    mqtt = lab.store.current_config.mqtt
    await lab.controller.execute(
        operation_id="window-2", mqtt=mqtt, value=True, duration=30, device="coordinator",
        call=Zigbee2MqttMqttClient(mqtt=mqtt).permit_join,
    )
    with pytest.raises(HTTPException) as error:
        await state.remove_config(lab.cfg.id)
    assert error.value.status_code == 502
    assert lab.gateway.base_topic is None and lab.store.current_config is None
    assert lab.controller.state_path.exists()
    assert state.registry.get(lab.cfg.id) is None
    assert lab.claims.get(stable_coordinator_identity("usb:a"))


async def test_failed_rollback_does_not_abandon_uncertain_target(lab, monkeypatch):
    async def fail(*args, **kwargs):
        raise OSError("check")

    def rollback_failed(result):
        raise OSError("rollback")

    monkeypatch.setattr(bridge, "check_mqtt_tcp", fail)
    monkeypatch.setattr(bridge, "rollback_config_write", rollback_failed)
    with pytest.raises(HTTPException):
        await bridge.apply_bridge(ApplyBridgeRequest(
            config={"serial": {"port": "/dev/test"}, "data_path": lab.cfg.data_path},
            coordinator_identity="usb:a", restart_policy="never", mqtt_check={},
        ))
    assert lab.claims.get(stable_coordinator_identity("usb:a"))
