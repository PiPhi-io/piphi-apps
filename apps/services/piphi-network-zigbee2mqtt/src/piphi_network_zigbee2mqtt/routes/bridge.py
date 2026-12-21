from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request

from ..adapter_detector import discover_adapters
from ..bridge_models import (
    ApplyBridgeRequest,
    ApplyBridgeResponse,
    CoordinatorClaimRepairRequest,
    CoordinatorClaimResponse,
    CoordinatorMigrationApplyRequest,
    CoordinatorMigrationApplyResponse,
    CoordinatorMigrationPlanRequest,
    CoordinatorProbeRequest,
    DeviceListRequest,
    EncryptedBackupExportRequest,
    EncryptedBackupImportRequest,
    MqttCheckRequest,
    MqttMessagesRequest,
    MqttPublishRequest,
    NetworkBackupRequest,
    NetworkMapRequest,
    NetworkRestoreRequest,
    PermitJoinRequest,
    PrerequisiteCheckRequest,
    SupervisorLogsRequest,
    SupervisorRequest,
    WriteBridgeRequest,
    WriteConfigRequest,
)
from ..broker_health import check_mqtt_tcp
from ..config_renderer import render_zigbee2mqtt_config
from ..config_store import rollback_config_write, write_config_atomic
from ..coordinator_claims import (
    CoordinatorClaimConflict,
    claim_owner_id,
    claim_store,
    stable_coordinator_identity,
)
from ..coordinator_migration import migration_plan_id, plan_coordinator_migration
from ..coordinator_probe import probe_coordinator
from ..mqtt_gateway import mqtt_gateway
from ..network_backup import (
    create_network_backup,
    export_encrypted_backup,
    import_encrypted_backup,
    restore_network_backup,
    verify_network_backup,
)
from ..state import close_commissioning, serialized_binding, sidecar_store
from ..stopped_coordinator_evidence import verify_stopped_coordinator_evidence
from ..supervisor import check_prerequisites, supervise, supervisor_logs
from ..zigbee2mqtt_mqtt import (
    Zigbee2MqttMqttClient,
    Zigbee2MqttMqttError,
    resolve_mqtt_settings,
)

router = APIRouter(prefix="/v1", tags=["zigbee2mqtt-bridge"])


@router.get("/snapshot")
async def snapshot():
    payload = sidecar_store.snapshot().model_dump(mode="json")
    payload["managed_mqtt"] = mqtt_gateway.snapshot()
    return payload


@router.post("/mqtt/messages")
async def mqtt_messages(payload: MqttMessagesRequest, request: Request):
    if not getattr(request.state, "zigbee_parent", False) or not all(
        mqtt_gateway.allows_parent_topic(topic, publish=False) for topic in payload.topics
    ):
        raise HTTPException(status_code=403, detail="Outside Zigbee parent topic scope")
    try:
        replay = mqtt_gateway.replay(
            payload.topics,
            after_sequence=payload.after_sequence,
        )
    except (ValueError, Zigbee2MqttMqttError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "messages": [
            {
                "sequence": message.sequence,
                "topic": message.topic,
                "payload": message.payload,
                **({"retain": True} if message.retain else {}),
            }
            for message in replay.messages
        ],
        "sequence": replay.cursor,
        "journal_id": replay.journal_id,
        "binding_generation": replay.binding_generation,
        "connected": replay.connected,
        "gap": replay.gap,
        "oldest_sequence": replay.oldest_sequence,
    }


@router.post("/mqtt/publish")
async def mqtt_publish(payload: MqttPublishRequest, request: Request):
    if not getattr(request.state, "zigbee_parent", False) or not mqtt_gateway.allows_parent_topic(
        payload.topic, publish=True
    ):
        raise HTTPException(status_code=403, detail="Outside Zigbee parent topic scope")
    if (not payload.dry_run and payload.topic.strip().rstrip("/").endswith("/set")
            and not payload.binding_generation):
        raise HTTPException(status_code=409, detail="Missing MQTT binding generation")
    try:
        return await asyncio.to_thread(
            mqtt_gateway.publish_json,
            payload.topic,
            payload.payload,
            dry_run=payload.dry_run,
            binding_generation=payload.binding_generation,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Zigbee2MqttMqttError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/adapters")
async def adapters():
    return {"adapters": discover_adapters()}


@router.post("/coordinator/probe")
async def coordinator_probe(payload: CoordinatorProbeRequest):
    try:
        return probe_coordinator(payload.port)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/network-backup")
async def network_backup(payload: NetworkBackupRequest):
    try:
        probe = _probe_or_verify_managed_stop(
            payload,
            port=payload.coordinator_port,
            operation="network_backup",
        )
        if not probe.available or not probe.exclusive_verified:
            raise ValueError(probe.message or "Coordinator workload must be stopped and fenced.")
        return create_network_backup(
            payload.data_path,
            adapter_family=payload.adapter_family,
            adapter_backup_supported=payload.adapter_backup_supported,
            workload_fenced=True,
            zigbee2mqtt_version=payload.zigbee2mqtt_version,
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/network-backup/export")
async def network_backup_export(payload: EncryptedBackupExportRequest):
    try:
        return export_encrypted_backup(
            backup_path=payload.backup_path,
            expected_sha256=payload.backup_sha256,
            passphrase=payload.passphrase,
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/network-backup/import")
async def network_backup_import(payload: EncryptedBackupImportRequest):
    try:
        return import_encrypted_backup(
            data_path=payload.data_path,
            export_path=payload.export_path,
            expected_sha256=payload.export_sha256,
            passphrase=payload.passphrase,
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/coordinator-migration/plan")
async def coordinator_migration_plan(payload: CoordinatorMigrationPlanRequest):
    try:
        return plan_coordinator_migration(
            payload,
            probe=lambda port: _probe_or_verify_managed_stop(
                payload,
                port=port,
                operation="coordinator_migration_plan",
            ),
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/coordinator-migration/apply", response_model=CoordinatorMigrationApplyResponse)
@serialized_binding
async def coordinator_migration_apply(payload: CoordinatorMigrationApplyRequest):
    if not payload.confirm_migration:
        raise HTTPException(status_code=400, detail="Coordinator migration requires explicit confirmation.")
    plan_request = CoordinatorMigrationPlanRequest.model_validate(
        payload.model_dump(exclude={"plan_id", "confirm_migration"})
    )
    if migration_plan_id(plan_request) != payload.plan_id:
        raise HTTPException(status_code=409, detail="Coordinator migration plan no longer matches the request.")
    try:
        plan_coordinator_migration(
            plan_request,
            probe=lambda port: _probe_or_verify_managed_stop(
                payload,
                port=port,
                operation="coordinator_migration_apply",
            ),
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    identity = stable_coordinator_identity(payload.target_coordinator_identity)
    owner_id = claim_owner_id()
    previous_identity = sidecar_store.coordinator_identity
    previous_owner = sidecar_store.coordinator_owner_id
    previous_generation = sidecar_store.coordinator_claim_generation
    claimed_target = previous_identity != identity or previous_owner != owner_id
    restore_result = None
    target_claim = None
    try:
        target_claim = claim_store.claim(
            identity,
            owner_id,
            expected_generation=(
                previous_generation
                if previous_identity == identity and previous_owner == owner_id
                else None
            ),
        )
        claim_store.assert_fence(identity, owner_id, target_claim.generation)
        if sidecar_store.current_config is None:
            raise ValueError("A current Zigbee2MQTT configuration is required for guided migration.")
        if claimed_target:
            await close_commissioning(sidecar_store.current_config.mqtt)
            claim_store.assert_fence(identity, owner_id, target_claim.generation)
        restore_result = restore_network_backup(
            data_path=payload.data_path,
            backup_path=payload.backup_path,
            expected_sha256=payload.backup_sha256,
            adapter_family=payload.target_adapter_family,
            rollback_adapter_family=payload.source_adapter_family,
            workload_fenced=True,
            post_restore_verify=_verify_restored_essentials,
        )
        migrated_config = sidecar_store.current_config.model_copy(
            update={
                "serial": sidecar_store.current_config.serial.model_copy(
                    update={
                        "port": payload.target_coordinator_port,
                        "adapter": payload.target_adapter,
                    }
                )
            }
        )
        rendered = render_zigbee2mqtt_config(migrated_config)
        target_path = f"{payload.data_path.rstrip('/')}/configuration.yaml"
        write_result = write_config_atomic(rendered.yaml, target_path)
        rendered.config_path = write_result.config_path
        rendered.config_hash = write_result.config_hash
        if claimed_target:
            mqtt_gateway.stop()
            sidecar_store.clear()
        sidecar_store.current_config = migrated_config
        sidecar_store.current_render = rendered
        sidecar_store.config_path = write_result.config_path
        sidecar_store.config_hash = write_result.config_hash
        sidecar_store.coordinator_identity = identity
        sidecar_store.coordinator_owner_id = owner_id
        sidecar_store.coordinator_claim_generation = target_claim.generation
        sidecar_store.last_error = None
    except CoordinatorClaimConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        if restore_result is not None:
            try:
                restore_network_backup(
                    data_path=payload.data_path,
                    backup_path=restore_result.rollback_backup.backup_path,
                    expected_sha256=restore_result.rollback_backup.backup_sha256,
                    adapter_family=payload.source_adapter_family,
                    workload_fenced=True,
                    post_restore_verify=_verify_restored_essentials,
                )
            except (OSError, ValueError) as rollback_exc:
                # Keep the target fenced when we cannot establish which config is on disk.
                claimed_target = False
                sidecar_store.last_error = "Coordinator migration and automatic rollback both failed."
                raise HTTPException(status_code=500, detail=sidecar_store.last_error) from rollback_exc
        sidecar_store.last_error = f"Coordinator migration failed and was rolled back: {exc}"
        raise HTTPException(status_code=409, detail=sidecar_store.last_error) from exc
    finally:
        if claimed_target and target_claim and sidecar_store.coordinator_identity != identity:
            claim_store.release(identity, owner_id, target_claim.generation)

    # The migration probe covers the target only, never the previous coordinator.
    assert restore_result is not None
    return CoordinatorMigrationApplyResponse(
        migrated=True,
        plan_id=payload.plan_id,
        target_coordinator_identity=identity,
        target_coordinator_port=payload.target_coordinator_port,
        restored_files=restore_result.files,
        rollback_backup=restore_result.rollback_backup,
        message="Coordinator migration restored and configured; Core restart and post-migration verification are required.",
    )


@router.post("/network-restore")
@serialized_binding
async def network_restore(payload: NetworkRestoreRequest):
    if not payload.confirm_restore:
        raise HTTPException(status_code=400, detail="Network restore requires explicit confirmation.")
    try:
        probe = _probe_or_verify_managed_stop(
            payload,
            port=payload.coordinator_port,
            operation="network_restore",
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not probe.available or not probe.exclusive_verified:
        raise HTTPException(
            status_code=409,
            detail=probe.message or "Coordinator must be stopped before restore.",
        )
    identity = stable_coordinator_identity(payload.coordinator_identity)
    owner_id = claim_owner_id()
    already_owned = (
        sidecar_store.coordinator_identity == identity
        and sidecar_store.coordinator_owner_id == owner_id
    )
    temporary_claim = None
    try:
        temporary_claim = claim_store.claim(
            identity,
            owner_id,
            expected_generation=(
                sidecar_store.coordinator_claim_generation if already_owned else None
            ),
        )
        claim_store.assert_fence(identity, owner_id, temporary_claim.generation)
        if already_owned and sidecar_store.current_config:
            await close_commissioning(sidecar_store.current_config.mqtt)
            claim_store.assert_fence(identity, owner_id, temporary_claim.generation)
            mqtt_gateway.stop()
        result = restore_network_backup(
            data_path=payload.data_path,
            backup_path=payload.backup_path,
            expected_sha256=payload.backup_sha256,
            adapter_family=payload.adapter_family,
            workload_fenced=True,
            post_restore_verify=_verify_restored_essentials,
        )
        if already_owned:
            sidecar_store.clear()
            sidecar_store.coordinator_identity = identity
            sidecar_store.coordinator_owner_id = owner_id
            sidecar_store.coordinator_claim_generation = temporary_claim.generation
        return result
    except CoordinatorClaimConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        if not already_owned and temporary_claim:
            claim_store.release(identity, owner_id, temporary_claim.generation)


@router.post("/coordinator-claim/repair", response_model=CoordinatorClaimResponse)
@serialized_binding
async def coordinator_claim_repair(payload: CoordinatorClaimRepairRequest):
    if not payload.confirm_stale_repair:
        raise HTTPException(status_code=400, detail="Stale coordinator claim repair requires confirmation.")
    identity = stable_coordinator_identity(payload.coordinator_identity)
    requester = claim_owner_id()
    if sidecar_store.coordinator_identity not in (None, identity):
        raise HTTPException(status_code=409, detail="A different coordinator is active")
    try:
        probe = _probe_or_verify_managed_stop(
            payload,
            port=payload.coordinator_port,
            operation="coordinator_claim_repair",
        )
        if not probe.available or not probe.exclusive_verified:
            raise ValueError(probe.message or "Coordinator workload is not fenced for stale repair.")
        replacement = claim_store.repair_stale(
            identity,
            requester_owner_id=requester,
            expected_generation=payload.expected_generation,
            owner_is_live=lambda owner: (
                sidecar_store.coordinator_identity == identity
                and sidecar_store.coordinator_owner_id == owner
                and sidecar_store.coordinator_claim_generation == payload.expected_generation
            ),
        )
    except (CoordinatorClaimConflict, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    sidecar_store.coordinator_identity = identity
    sidecar_store.coordinator_owner_id = requester
    sidecar_store.coordinator_claim_generation = replacement.generation
    return CoordinatorClaimResponse(
        coordinator_identity=identity,
        owner_id=requester,
        generation=replacement.generation,
        lease_expires_at=replacement.expires_at,
    )


def _probe_or_verify_managed_stop(payload, *, port: str, operation: str):
    if payload.coordinator_stop_authority == "local":
        return probe_coordinator(port)
    evidence = payload.stopped_coordinator_evidence
    if evidence is None:
        raise ValueError("Core-managed operation is missing stopped-coordinator evidence.")
    identity = (
        payload.coordinator_identity
        if hasattr(payload, "coordinator_identity")
        else payload.target_coordinator_identity
    )
    verify_stopped_coordinator_evidence(
        evidence,
        operation=operation,
        coordinator_identity=identity,
    )
    from ..bridge_models import CoordinatorProbeResponse

    return CoordinatorProbeResponse(
        available=True,
        in_use=False,
        method="core_managed_helper_evidence",
        exclusive_verified=True,
        message="Core confirmed the managed Zigbee2MQTT workload is stopped.",
    )


@router.post("/devices")
@serialized_binding
async def devices(payload: DeviceListRequest | None = None):
    request = payload or DeviceListRequest()
    try:
        mqtt_settings = resolve_mqtt_settings(
            current=sidecar_store.current_config.mqtt if sidecar_store.current_config else None,
            server=request.server,
            base_topic=request.base_topic,
        )
        result = await Zigbee2MqttMqttClient(
            mqtt=mqtt_settings,
            timeout_seconds=request.timeout_seconds,
        ).list_devices(dry_run=request.dry_run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Zigbee2MqttMqttError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    sidecar_store.last_devices = result
    return result


@router.get("/devices")
async def devices_get():
    return await devices(DeviceListRequest())


@router.post("/network-map")
@serialized_binding
async def network_map(payload: NetworkMapRequest | None = None):
    request = payload or NetworkMapRequest()
    try:
        mqtt_settings = resolve_mqtt_settings(
            current=sidecar_store.current_config.mqtt if sidecar_store.current_config else None,
            server=request.server,
            base_topic=request.base_topic,
        )
        result = await Zigbee2MqttMqttClient(
            mqtt=mqtt_settings,
            timeout_seconds=request.timeout_seconds,
        ).network_map(routes=request.routes, dry_run=request.dry_run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Zigbee2MqttMqttError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    sidecar_store.last_network_map = result
    return result


@router.get("/network-map")
async def network_map_get():
    if sidecar_store.last_network_map is None:
        raise HTTPException(status_code=404, detail="No Zigbee network map has been scanned yet.")
    return sidecar_store.last_network_map


@router.post("/permit-join")
@serialized_binding
async def permit_join(payload: PermitJoinRequest):
    try:
        current = sidecar_store.current_config
        if not payload.dry_run and (
            not current or payload.server not in (None, current.mqtt.server)
            or payload.base_topic not in (None, current.mqtt.base_topic)
        ):
            raise HTTPException(status_code=409, detail="Commissioning requires the active bridge")
        mqtt_settings = resolve_mqtt_settings(
            current=sidecar_store.current_config.mqtt if sidecar_store.current_config else None,
            server=payload.server,
            base_topic=payload.base_topic,
        )
        client = Zigbee2MqttMqttClient(
            mqtt=mqtt_settings,
            timeout_seconds=payload.timeout_seconds,
        )
        from ..commissioning import permit_join_controller

        result = await permit_join_controller.execute(
            operation_id=payload.operation_id,
            mqtt=mqtt_settings,
            value=payload.value,
            duration=payload.time,
            device=payload.device,
            call=client.permit_join,
            dry_run=payload.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Zigbee2MqttMqttError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    sidecar_store.last_permit_join = result
    return result


@router.post("/config/render")
async def render_config(payload: WriteConfigRequest):
    rendered = render_zigbee2mqtt_config(payload.config)
    if payload.config_path:
        rendered.config_path = payload.config_path
    sidecar_store.current_render = rendered
    sidecar_store.last_error = None
    return rendered


@router.post("/config/write")
@serialized_binding
async def write_config(payload: WriteBridgeRequest):
    result = await _apply(ApplyBridgeRequest(
        **dict(payload), restart_policy="never", mqtt_check=None
    ))
    return {"rendered": result.rendered, "write": result.write}


@router.post("/apply")
@serialized_binding
async def apply_bridge(payload: ApplyBridgeRequest) -> ApplyBridgeResponse:
    return await _apply(payload)


async def _apply(payload: ApplyBridgeRequest) -> ApplyBridgeResponse:
    _require_safe_network_change(payload)
    rendered = render_zigbee2mqtt_config(payload.config)
    target_path = payload.config_path or f"{payload.config.data_path.rstrip('/')}/configuration.yaml"
    identity = stable_coordinator_identity(payload.coordinator_identity)
    owner = claim_owner_id()
    same_claim = (identity, owner) == (
        sidecar_store.coordinator_identity, sidecar_store.coordinator_owner_id
    )
    if not same_claim:
        probe = probe_coordinator(payload.config.serial.port)
        if not probe.available:
            raise HTTPException(status_code=409, detail=probe.message or "Coordinator unavailable")
    expected = sidecar_store.coordinator_claim_generation if same_claim else None
    supervisor_result = None
    mqtt_result = None
    ok = False
    try:
        with claim_store.reserve(identity, owner, expected) as reservation:
            claim = reservation.claim
            write_result = write_config_atomic(rendered.yaml, target_path)
            try:
                rendered.config_path = write_result.config_path
                restart_required = _restart_required(payload.restart_policy, write_result.changed)
                if restart_required and payload.supervisor is not None:
                    # A failed or cancelled real restart may already have started a workload.
                    if not payload.supervisor.dry_run:
                        reservation.retain = True
                    supervisor_result = await supervise("restart", payload.supervisor)
                    sidecar_store.last_supervisor = supervisor_result
                supervised = supervisor_result is None or supervisor_result.ok
                if supervised and payload.mqtt_check is not None:
                    check = payload.mqtt_check
                    mqtt_result = await check_mqtt_tcp(
                        check.server or payload.config.mqtt.server,
                        timeout_seconds=check.timeout_seconds, dry_run=check.dry_run,
                    )
                    sidecar_store.last_mqtt_check = mqtt_result
                if supervised and (mqtt_result is None or mqtt_result.ok):
                    previous = sidecar_store.current_config
                    rebind = not same_claim or previous is None or previous.mqtt != payload.config.mqtt
                    if previous and rebind:
                        await close_commissioning(previous.mqtt)
                    claim_store.assert_fence(identity, owner, claim.generation)
                    if rebind:
                        mqtt_gateway.stop()
                        sidecar_store.clear()
                    sidecar_store.last_supervisor = supervisor_result
                    sidecar_store.last_mqtt_check = mqtt_result
                    sidecar_store.current_config = payload.config
                    sidecar_store.current_render = rendered
                    sidecar_store.config_path = write_result.config_path
                    sidecar_store.config_hash = write_result.config_hash
                    sidecar_store.last_error = None
                    sidecar_store.coordinator_identity = identity
                    sidecar_store.coordinator_owner_id = owner
                    sidecar_store.coordinator_claim_generation = claim.generation
                    reservation.retain = True
                    ok = True
            finally:
                if not ok:
                    sidecar_store.last_error = "Bridge apply failed."
                    try:
                        rollback_config_write(write_result)
                    except BaseException:
                        reservation.retain = True
                        raise
    except CoordinatorClaimConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400 if isinstance(exc, ValueError) else 500, detail=str(exc)) from exc
    return ApplyBridgeResponse(
        ok=ok,
        rendered=rendered,
        write=write_result,
        restart_required=restart_required,
        supervisor=supervisor_result,
        mqtt_check=mqtt_result,
        message=_apply_message(payload.restart_policy, write_result.changed, restart_required)
        if ok else sidecar_store.last_error,
        rolled_back=not ok and write_result.changed,
    )


@router.post("/supervisor/status")
async def supervisor_status(payload: SupervisorRequest):
    result = await supervise("status", payload)
    sidecar_store.last_supervisor = result
    return result


@router.post("/supervisor/start")
@serialized_binding
async def supervisor_start(payload: SupervisorRequest):
    result = await supervise("start", payload)
    sidecar_store.last_supervisor = result
    return result


@router.post("/supervisor/stop")
@serialized_binding
async def supervisor_stop(payload: SupervisorRequest):
    current = sidecar_store.current_config
    identity = sidecar_store.coordinator_identity
    owner = sidecar_store.coordinator_owner_id
    generation = sidecar_store.coordinator_claim_generation
    result = await supervise("stop", payload)
    sidecar_store.last_supervisor = result
    if (
        not payload.dry_run and result.ok and result.action == "stop"
        and result.status == "stopped" and result.mode == payload.mode == "pm2"
        and current and current.runtime == "native"
        and identity and owner == claim_owner_id() and generation is not None
        and current is sidecar_store.current_config
        and (identity, owner, generation) == (
            sidecar_store.coordinator_identity, sidecar_store.coordinator_owner_id,
            sidecar_store.coordinator_claim_generation,
        )
    ):
        claim_store.assert_fence(identity, owner, generation)
        mqtt_gateway.stop()
        await close_commissioning(current.mqtt)
        claim_store.assert_fence(identity, owner, generation)
        if claim_store.release(identity, owner, generation):
            sidecar_store.clear()
    return result


@router.post("/supervisor/restart")
@serialized_binding
async def supervisor_restart(payload: SupervisorRequest):
    result = await supervise("restart", payload)
    sidecar_store.last_supervisor = result
    return result


@router.post("/supervisor/logs")
async def logs(payload: SupervisorLogsRequest):
    result = await supervisor_logs(payload)
    sidecar_store.last_supervisor = result
    return result


@router.post("/prerequisites")
async def prerequisites(payload: PrerequisiteCheckRequest):
    return await check_prerequisites(payload)


@router.post("/mqtt/check")
async def mqtt_check(payload: MqttCheckRequest | None = None):
    request = payload or MqttCheckRequest()
    server = request.server
    if not server:
        if sidecar_store.current_config is None:
            raise HTTPException(status_code=400, detail="MQTT server is required before bridge config is rendered.")
        server = sidecar_store.current_config.mqtt.server
    try:
        result = await check_mqtt_tcp(server, timeout_seconds=request.timeout_seconds, dry_run=request.dry_run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    sidecar_store.last_mqtt_check = result
    return result


def _restart_required(policy: str, changed: bool) -> bool:
    if policy == "always":
        return True
    if policy == "never":
        return False
    return changed


def _require_safe_network_change(payload: WriteConfigRequest) -> None:
    current = sidecar_store.current_config
    if current is None:
        return
    previous = current.advanced
    requested = payload.config.advanced
    identity_changed = (
        previous.pan_id,
        previous.ext_pan_id,
        previous.network_key,
        previous.channel,
    ) != (
        requested.pan_id,
        requested.ext_pan_id,
        requested.network_key,
        requested.channel,
    )
    if identity_changed:
        if not payload.acknowledge_network_change_warning:
            raise HTTPException(
                status_code=409,
                detail="Changing Zigbee channel or network identity can strand devices; acknowledge the warning.",
            )
        if not payload.confirm_network_change:
            raise HTTPException(status_code=409, detail="Zigbee network change requires confirmation.")
        try:
            verify_network_backup(payload.backup_path, payload.backup_sha256)
            probe = _probe_or_verify_managed_stop(
                payload,
                port=payload.config.serial.port,
                operation="network_change",
            )
            if not probe.available or not probe.exclusive_verified:
                raise ValueError(probe.message or "Coordinator workload must be stopped and fenced.")
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc


def _verify_restored_essentials(root, _metadata) -> bool:
    return (root / "configuration.yaml").is_file() and (root / "database.db").is_file()


def _apply_message(policy: str, changed: bool, restart_required: bool) -> str:
    if restart_required:
        return "configuration applied; restart requested"
    if not changed:
        return "configuration unchanged; restart skipped"
    if policy == "never":
        return "configuration changed; restart skipped by policy"
    return "configuration applied"
