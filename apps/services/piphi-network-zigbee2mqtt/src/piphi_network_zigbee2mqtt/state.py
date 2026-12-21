from __future__ import annotations

import asyncio
from functools import wraps
from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
)

from .bridge_models import MqttSettings, SerialSettings, SidecarStore, Zigbee2MqttBridgeConfig
from .config_renderer import render_zigbee2mqtt_config
from .config_store import rollback_config_write, write_config_atomic
from .contract import CAPABILITIES, COMMANDS
from .coordinator_claims import (
    CoordinatorClaimConflict,
    claim_owner_id,
    claim_store,
    stable_coordinator_identity,
)
from .coordinator_probe import probe_coordinator
from .mqtt_gateway import mqtt_gateway
from .schemas import DeviceConfig
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION, validate_transport
from .stopped_coordinator_evidence import verify_stopped_coordinator_evidence
from .zigbee2mqtt_mqtt import Zigbee2MqttMqttClient

starter = create_runtime_starter(
    integration_id=INTEGRATION_ID,
    integration_name=INTEGRATION_NAME,
    version=INTEGRATION_VERSION,
)
runtime = starter.runtime
registry = starter.registry
telemetry = starter.telemetry_client
config_sync = starter.config_sync

capabilities = CAPABILITIES
commands = COMMANDS
sidecar_store = SidecarStore()
_binding_lock = asyncio.Lock()


def serialized_binding(operation):
    """Serialize changes and asynchronous observations of the single bridge."""
    @wraps(operation)
    async def guarded(*args, **kwargs):
        async with _binding_lock:
            return await operation(*args, **kwargs)

    return guarded


async def close_commissioning(mqtt: MqttSettings) -> None:
    from .commissioning import permit_join_controller

    await permit_join_controller.close(mqtt, Zigbee2MqttMqttClient(mqtt=mqtt).permit_join)


async def revoke_binding() -> None:
    # Revoking this provider is not proof the separately managed radio stopped.
    previous = sidecar_store.current_config
    mqtt_gateway.stop()
    sidecar_store.clear()
    if previous:
        try:
            await close_commissioning(previous.mqtt)
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(
                status_code=502, detail="Provider revoked; commissioning close remains unconfirmed"
            ) from exc


def _require_current_owner(entry: dict[str, Any]) -> None:
    identity = (entry.get("config") or {}).get("coordinator_identity")
    if (
        not identity
        or sidecar_store.coordinator_identity != stable_coordinator_identity(identity)
        or sidecar_store.coordinator_owner_id != claim_owner_id()
    ):
        raise HTTPException(status_code=409, detail="Coordinator binding changed")


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
    return {
        **identity,
        "host": config.host,
        "alias": config.alias,
        "config": config.model_dump(exclude={"mqtt_password"}),
    }


def append_runtime_event(
    event_type: str,
    device: dict[str, Any],
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    event = build_local_event_record(
        event_type=event_type,
        device=device,
        payload=payload or {},
        source=INTEGRATION_ID,
        severity="info",
    )
    registry.append_event(event)
    return event


def get_entry_or_404(config_id: str) -> dict[str, Any]:
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown config_id={config_id}")
    return entry


@serialized_binding
async def apply_config(config: DeviceConfig) -> None:
    validate_transport()
    entry = make_entry(config)
    if config.serial_port:
        if not config.coordinator_identity:
            raise HTTPException(status_code=400, detail="A stable coordinator_identity is required.")
        selected_coordinator_identity = config.coordinator_identity.strip()
        coordinator_identity = stable_coordinator_identity(selected_coordinator_identity)
        owner_id = claim_owner_id()
        previous_identity = sidecar_store.coordinator_identity
        previous_owner_id = sidecar_store.coordinator_owner_id
        previous_generation = sidecar_store.coordinator_claim_generation
        if config.coordinator_stop_authority == "core_managed_helper":
            evidence = config.stopped_coordinator_evidence
            if evidence is None:
                raise HTTPException(
                    status_code=409,
                    detail="Core-managed config sync is missing stopped-coordinator evidence.",
                )
            try:
                verify_stopped_coordinator_evidence(
                    evidence,
                    operation="config_sync",
                    coordinator_identity=selected_coordinator_identity,
                )
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        mqtt_base_topic = config.mqtt_base_topic.strip().strip("/")
        topic_prefix = str(config.mqtt_topic_prefix or "").strip().strip("/")
        if topic_prefix and not mqtt_base_topic.startswith(f"{topic_prefix}/"):
            mqtt_base_topic = f"{topic_prefix}/{mqtt_base_topic}"
        bridge_config = Zigbee2MqttBridgeConfig(
            mqtt=MqttSettings(
                server=config.mqtt_server,
                user=config.mqtt_username,
                password=config.mqtt_password,
                base_topic=mqtt_base_topic,
                ca=config.mqtt_ca_file,
                cert=config.mqtt_cert_file,
                key=config.mqtt_key_file,
            ),
            serial=SerialSettings(port=config.serial_port, adapter=config.adapter),
            data_path=config.data_path,
        )
        rendered = render_zigbee2mqtt_config(bridge_config)
        target_path = f"{bridge_config.data_path.rstrip('/')}/configuration.yaml"
        same_claim = (previous_identity, previous_owner_id) == (coordinator_identity, owner_id)
        if not same_claim and config.coordinator_stop_authority == "local":
            probe = probe_coordinator(config.serial_port)
            if not probe.available:
                raise HTTPException(
                    status_code=409,
                    detail=probe.message or "Coordinator is unavailable or already in use.",
                )
        previous = sidecar_store.current_config
        old_entry = registry.get(config.id) or {}
        old_config = old_entry.get("config") or {}
        rebind = (
            not same_claim or sidecar_store.active_config_id != config.id
            or previous is None or previous.mqtt != bridge_config.mqtt
            or old_config.get("mqtt_binding") != config.mqtt_binding
            or old_config.get("mqtt_credential_generation") != config.mqtt_credential_generation
        )
        try:
            with claim_store.reserve(
                coordinator_identity, owner_id, previous_generation if same_claim else None
            ) as reservation:
                claim = reservation.claim
                if rebind:
                    # Close with the original credentials, before switching brokers.
                    await close_commissioning(previous.mqtt if previous else bridge_config.mqtt)
                    claim_store.assert_fence(coordinator_identity, owner_id, claim.generation)
                write_result = write_config_atomic(rendered.yaml, target_path)
                was_connected = mqtt_gateway.base_topic is not None
                try:
                    if rebind:
                        mqtt_gateway.stop()
                    mqtt_gateway.configure(bridge_config.mqtt)
                    if mqtt_gateway.status == "error":
                        raise RuntimeError("MQTT gateway setup failed")
                    claim_store.assert_fence(coordinator_identity, owner_id, claim.generation)
                except BaseException:
                    mqtt_gateway.stop()
                    try:
                        rollback_config_write(write_result)
                    except BaseException:
                        reservation.retain = True
                        raise
                    if previous and was_connected:
                        claim_store.assert_fence(previous_identity, previous_owner_id, previous_generation)
                        mqtt_gateway.configure(previous.mqtt)
                    raise
                reservation.retain = True
        except CoordinatorClaimConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (OSError, ValueError) as exc:
            sidecar_store.last_error = f"Could not apply Zigbee2MQTT configuration: {exc}"
            raise HTTPException(status_code=400, detail=sidecar_store.last_error) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail="Bridge setup failed") from exc

        rendered.config_path = write_result.config_path
        rendered.config_hash = write_result.config_hash
        if rebind:
            sidecar_store.clear()
        sidecar_store.active_config_id = config.id
        sidecar_store.current_config = bridge_config
        sidecar_store.current_render = rendered
        sidecar_store.config_path = write_result.config_path
        sidecar_store.config_hash = write_result.config_hash
        sidecar_store.last_error = None
        sidecar_store.coordinator_identity = coordinator_identity
        sidecar_store.coordinator_owner_id = owner_id
        sidecar_store.coordinator_claim_generation = claim.generation
    elif sidecar_store.active_config_id == config.id:
        _require_current_owner(registry.get(config.id) or {})
        registry.remove(config.id)
        await revoke_binding()

    registry.set(config.id, entry)
    registry.update_state(
        config.id,
        {
            "connected": True,
            "zigbee_network_topology": (
                sidecar_store.last_network_map.model_dump(mode="json", exclude={"server"})
                if sidecar_store.last_network_map
                else None
            ),
            "host": config.host,
            "alias": config.alias,
            "config_id": entry["config_id"],
        },
        device_id=entry["device_id"],
    )
    append_runtime_event(
        "runtime.config.applied",
        entry,
        {"host": config.host, "alias": config.alias},
    )


@serialized_binding
async def remove_config(config_id: str) -> bool:
    entry = registry.get(config_id)
    if entry is None:
        return False
    active = sidecar_store.active_config_id == config_id
    if active:
        _require_current_owner(entry)
    registry.remove(config_id)
    if active:
        await revoke_binding()
    append_runtime_event(
        "runtime.config.removed",
        entry,
        {"host": entry.get("host"), "alias": entry.get("alias")},
    )
    return True
