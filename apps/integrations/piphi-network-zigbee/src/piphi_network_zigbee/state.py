from __future__ import annotations

import asyncio
import logging
import threading
from datetime import UTC, datetime
from functools import partial
from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    EventClient,
    RuntimeProcessState,
    TelemetryClient,
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
    dispatch_event_delivery,
    dispatch_telemetry_delivery,
    schedule_event_delivery,
    schedule_telemetry_delivery,
)

from .contract import CAPABILITIES, COMMANDS
from .mqtt_runtime import (
    MAX_OBSERVATION_AGE,
    STATE_FIELDS,
    SourceObservation,
    ZigbeeMqttSubscription,
    availability_value,
    matches_entry,
    normalize_state_payload,
    observation_metric,
    parse_source_time,
    subscriptions_for_entry,
)
from .persistence import load_retired_ids, retire_config, save_entries
from .schemas import DeviceConfig
from .settings import (
    DEFAULT_MQTT_BASE_TOPIC,
    INTEGRATION_ID,
    INTEGRATION_NAME,
    INTEGRATION_VERSION,
)
from .sidecar_client import SidecarMessageSubscriber, device_sidecar_url
from .zigbee_devices import (
    capability_metadata_from_exposes,
    infer_capabilities,
    normalize_exposes,
)

starter = create_runtime_starter(
    integration_id=INTEGRATION_ID,
    integration_name=INTEGRATION_NAME,
    version=INTEGRATION_VERSION,
)
runtime = starter.runtime
registry = starter.registry
telemetry = starter.telemetry_client
event_client = starter.event_client
config_sync = starter.config_sync

capabilities = CAPABILITIES
commands = COMMANDS
SubscriptionGroup = tuple[str, str]  # Sidecar URL and configured MQTT base.
mqtt_subscribers: dict[SubscriptionGroup, SidecarMessageSubscriber] = {}
mqtt_subscription_errors: dict[SubscriptionGroup, str] = {}
pending_forgets: dict[str, dict[str, Any]] = {}
logger = logging.getLogger(__name__)
_observation_lock = threading.Lock()
_latest_observations: dict[tuple[str, str, str], tuple[datetime, object | None]] = {}


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
    config_id = _entry_id_for_config(config)
    capabilities = config.capabilities or infer_capabilities(config.definition)
    mqtt_base_topic = config.mqtt_base_topic or DEFAULT_MQTT_BASE_TOPIC
    mqtt_topic = config.mqtt_topic or f"{mqtt_base_topic.strip('/')}/{config.friendly_name}"
    exposes = config.exposes or normalize_exposes(config.definition)
    capability_metadata = config.capability_metadata or capability_metadata_from_exposes(exposes)
    return {
        **identity,
        "config_id": config_id,
        "device_id": config.ieee_address,
        "friendly_name": config.friendly_name,
        "ieee_address": config.ieee_address,
        "alias": config.alias,
        "model_id": config.model_id,
        "vendor": config.vendor,
        "description": config.description,
        "device_type": config.device_type,
        "mqtt_base_topic": mqtt_base_topic,
        "mqtt_topic": mqtt_topic,
        "sidecar_base_url": config.sidecar_base_url,
        "capabilities": capabilities,
        "capability_metadata": capability_metadata,
        "exposes": exposes,
        "definition": config.definition,
        "control_enabled": config.control_enabled,
        "allowed_commands": config.allowed_commands,
        "config": config.model_dump(),
    }


def _entry_id_for_config(config: DeviceConfig) -> str:
    return str(config.config_id or config.id).strip()


def append_runtime_event(
    event_type: str,
    device: dict[str, Any],
    payload: dict[str, Any] | None = None,
    severity: str = "info",
) -> dict[str, Any]:
    event = build_local_event_record(
        event_type=event_type,
        device=device,
        payload=payload or {},
        source=INTEGRATION_ID,
        severity=severity,
    )
    registry.append_event(event)
    return event


def emit_security_transition_events(
    entry: dict[str, Any],
    previous_state: dict[str, Any],
    state_update: dict[str, Any],
) -> None:
    for capability, event_types, severity in (
        (
            "smoke",
            ("zigbee.safety.smoke.detected", "zigbee.safety.smoke.cleared"),
            "critical",
        ),
        (
            "carbon_monoxide",
            (
                "zigbee.safety.carbon_monoxide.detected",
                "zigbee.safety.carbon_monoxide.cleared",
            ),
            "critical",
        ),
        (
            "water_leak",
            ("zigbee.safety.leak.detected", "zigbee.safety.leak.cleared"),
            "warning",
        ),
    ):
        if capability not in previous_state or capability not in state_update:
            continue
        previous_value = previous_state.get(capability)
        current_value = state_update.get(capability)
        if (
            previous_value == current_value
            or not isinstance(previous_value, bool)
            or not isinstance(current_value, bool)
        ):
            continue
        _deliver_security_event(
            entry=entry,
            event_type=event_types[0] if current_value else event_types[1],
            payload={
                "capability": capability,
                "previous_value": previous_value,
                "current_value": current_value,
            },
            severity=severity,
        )


def _deliver_security_event(
    *,
    entry: dict[str, Any],
    event_type: str,
    payload: dict[str, Any],
    severity: str,
) -> None:
    append_runtime_event(event_type, entry, payload, severity)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        threading.Thread(
            target=_deliver_security_event_from_thread,
            kwargs={
                "entry": dict(entry),
                "event_type": event_type,
                "payload": dict(payload),
                "severity": severity,
            },
            daemon=True,
        ).start()
        return
    schedule_event_delivery(
        process_state=runtime.process_state,
        event_client=event_client,
        auth_context=runtime.auth,
        event_type=event_type,
        device=entry,
        payload=payload,
        source=INTEGRATION_ID,
        severity=severity,
        on_skipped=_log_event_skipped,
        on_error=_log_event_error,
    )


def _deliver_security_event_from_thread(
    *,
    entry: dict[str, Any],
    event_type: str,
    payload: dict[str, Any],
    severity: str,
) -> None:
    async def send() -> None:
        isolated_client = EventClient(
            process_state=RuntimeProcessState(),
            core_base_url=event_client.core_base_url,
            events_ingest_path=event_client.events_ingest_path,
            timeout_seconds=event_client.timeout_seconds,
        )
        await dispatch_event_delivery(
            event_client=isolated_client,
            auth_context=runtime.auth,
            event_type=event_type,
            device=entry,
            payload=payload,
            source=INTEGRATION_ID,
            severity=severity,
            on_skipped=_log_event_skipped,
            on_error=_log_event_error,
        )

    try:
        asyncio.run(send())
    except Exception as exc:  # noqa: BLE001 - delivery clients may raise provider exceptions
        _log_event_error(exc, {"event_type": event_type})


def _log_event_skipped(reason: str, context: dict[str, Any]) -> None:
    logger.debug("zigbee_event_skipped reason=%s context=%s", reason, context)


def _log_event_error(exc: Exception, context: dict[str, Any]) -> None:
    logger.warning("zigbee_event_delivery_failed error=%s context=%s", exc, context)


def get_entry_or_404(config_id: str) -> dict[str, Any]:
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown config_id={config_id}")
    return entry


def check_active_ids(incoming: set[str], deleted: set[str]) -> None:
    if incoming.intersection(load_retired_ids() | pending_forgets.keys() | deleted):
        raise HTTPException(status_code=409, detail="Forgotten Zigbee binding requires a new config_id")


async def apply_config(config: DeviceConfig) -> None:
    entry = make_entry(config)
    entry_id = _entry_id_for_config(config)
    previous_entry = registry.get(entry_id)
    previous_state = registry.state_snapshots.get(entry_id)
    registry.set(entry_id, entry)
    registry.update_state(
        entry_id,
        {
            "connected": False,
            "availability": None,
            "availability_status": "unknown",
            "availability_updated_at": datetime.now(UTC).isoformat(),
            "bridge_available": None,
            "friendly_name": config.friendly_name,
            "ieee_address": config.ieee_address,
            "alias": config.alias,
            "config_id": entry["config_id"],
            "mqtt_topic": entry["mqtt_topic"],
        },
        device_id=entry["device_id"],
    )
    try:
        reconcile_mqtt_subscriptions()
        save_entries(registry.entries)
    except Exception:
        registry.remove(entry_id)
        if previous_entry is not None:
            registry.set(entry_id, previous_entry)
        if previous_state is not None:
            registry.state_snapshots[entry_id] = previous_state
        reconcile_mqtt_subscriptions()
        raise
    append_runtime_event(
        "zigbee.config.applied",
        entry,
        {
            "friendly_name": config.friendly_name,
            "ieee_address": config.ieee_address,
            "alias": config.alias,
        },
    )


async def remove_config(config_id: str, *, forget: bool = False) -> bool:
    entry = registry.remove(config_id)
    if forget:
        if entry is not None:
            pending_forgets[config_id] = entry
        entry = pending_forgets.get(config_id)
        try:
            # A stale snapshot or a failed configs.json rewrite must not revive this ID.
            retire_config(config_id)
        except OSError as exc:
            raise HTTPException(503, "Local revocation not persisted; retry forget") from exc
        finally:
            reconcile_mqtt_subscriptions()
    if entry is None:
        return False
    try:
        if not forget:
            reconcile_mqtt_subscriptions()
        save_entries(registry.entries)
    except Exception as exc:
        if forget:
            raise HTTPException(503, "Local configuration cleanup failed; retry forget") from exc
        registry.set(config_id, entry)
        reconcile_mqtt_subscriptions()
        raise
    pending_forgets.pop(config_id, None)
    append_runtime_event(
        "zigbee.config.removed",
        entry,
        {
            "friendly_name": entry.get("friendly_name"),
            "alias": entry.get("alias"),
            "network_leave_requested": False,
        },
    )
    return True


def mark_state_stale(
    config_id: str, entry: dict[str, Any], reason: str, *, cursor: int | None = None,
    generation: str | None = None, journal_id: str | None = None,
) -> None:
    if registry.get(config_id) is not entry:
        return
    current = entry.get("latest_state") or {}
    update = {
        **current, "mqtt_sequence": cursor, "mqtt_generation": generation,
        "mqtt_journal_id": journal_id,
    }
    if current.get("availability_status") != "offline":
        update.update(
            connected=False, availability=None, availability_status="unknown",
            availability_reason=reason, availability_updated_at=datetime.now(UTC).isoformat(),
        )
    registry.update_state(config_id, update, device_id=entry["device_id"])


def reconcile_mqtt_subscriptions() -> None:
    desired = _subscriptions_by_sidecar()
    for group in list(mqtt_subscribers):
        if group not in desired:
            mqtt_subscribers.pop(group).stop()
            mqtt_subscription_errors.pop(group, None)
    for group, subscriptions in desired.items():
        sidecar_url, base_topic = group
        topics = [subscription.topic for subscription in subscriptions]
        topic_map = {subscription.topic: subscription for subscription in subscriptions}
        on_message = partial(
            _handle_sidecar_message, topic_map, sidecar_url=sidecar_url, base_topic=base_topic
        )
        existing = mqtt_subscribers.get(group)
        # A reassigned topic needs a fresh journal baseline, even at the same URL.
        if existing and getattr(existing, "topic_owners", None) == topic_map:
            continue
        if existing:
            existing.stop()
        subscriber = SidecarMessageSubscriber(
            base_url=sidecar_url,
            topics=topics,
            on_message=on_message,
            on_gap=lambda gap, url=sidecar_url, base=base_topic: _handle_bridge_availability(
                url, "unknown", base_topic=base,
                reason=f"journal_gap:{gap['from_sequence']}-{gap['to_sequence']}",
            ),
        )
        subscriber.on_unavailable = partial(
            _handle_bridge_availability, sidecar_url, "unknown",
            base_topic=base_topic, reason="sidecar_unavailable",
        )
        subscriber.topic_owners = topic_map
        subscriber.start()
        mqtt_subscribers[group] = subscriber


def stop_mqtt_subscriptions() -> None:
    for subscriber in mqtt_subscribers.values():
        subscriber.stop()
    mqtt_subscribers.clear()
    mqtt_subscription_errors.clear()


def mqtt_subscription_snapshot() -> dict[str, Any]:
    return {
        "running": any(subscriber.status in {"starting", "running"} for subscriber in mqtt_subscribers.values()),
        "servers": {
            (url if base == DEFAULT_MQTT_BASE_TOPIC else f"{url}#{base}"): {
                **subscriber.snapshot(),
                "mqtt_base_topic": base,
                "error": mqtt_subscription_errors.get((url, base)),
            }
            for (url, base), subscriber in sorted(mqtt_subscribers.items())
        },
    }


def _entry_base(entry: dict[str, Any]) -> str:
    return str(entry.get("mqtt_base_topic") or DEFAULT_MQTT_BASE_TOPIC).strip("/")


def subscriber_for(entry: dict[str, Any]) -> SidecarMessageSubscriber | None:
    group = device_sidecar_url(entry.get("sidecar_base_url")), _entry_base(entry)
    return mqtt_subscribers.get(group)


def _subscriptions_by_sidecar() -> dict[SubscriptionGroup, list[ZigbeeMqttSubscription]]:
    # The provider authorizes the entire batch. A stale base must have its own
    # request, retry cycle and journal cursor, even on the same worker URL.
    grouped: dict[SubscriptionGroup, list[ZigbeeMqttSubscription]] = {}
    for entry in registry.entries.values():
        sidecar_url = device_sidecar_url(entry.get("sidecar_base_url"))
        subscriptions = subscriptions_for_entry(entry)
        if subscriptions:
            grouped.setdefault((sidecar_url, _entry_base(entry)), []).extend(subscriptions)
    for (_, base_topic), target in grouped.items():
        target.extend(
            ZigbeeMqttSubscription(
                topic=f"{base_topic}/bridge/{suffix}",
                config_id="__bridge__",
                device_id="__bridge__",
                kind="bridge",
            )
            for suffix in ("state", "info", "health")
        )
    return grouped


def _handle_sidecar_message(
    topic_map: dict[str, ZigbeeMqttSubscription],
    topic: str,
    payload: Any,
    *,
    sidecar_url: str | None = None,
    base_topic: str = DEFAULT_MQTT_BASE_TOPIC,
) -> None:
    subscription = topic_map.get(topic)
    if subscription is None:
        return
    if subscription.kind == "bridge":
        status, reason = _bridge_status(payload)
        if status:
            _handle_bridge_availability(
                sidecar_url or device_sidecar_url(None), status, base_topic=base_topic, reason=reason
            )
        return
    if subscription.kind == "availability":
        if isinstance(payload, dict):
            entry = registry.get(subscription.config_id)
            if not entry or not matches_entry(payload, entry):
                return
        normalized = {"availability": availability_value(payload)}
    elif isinstance(payload, dict):
        normalized = payload
    else:
        return
    _handle_mqtt_payload(subscription, normalized)


def _bridge_status(payload: Any) -> tuple[str | None, str | None]:
    if isinstance(payload, dict):
        value = payload.get("state", payload.get("status", payload.get("healthy")))
        reason = str(payload.get("reason") or "").strip() or None
    else:
        value = payload
        reason = None
    if isinstance(value, bool):
        return ("online" if value else "offline"), reason
    token = str(value or "").strip().lower()
    if token in {"online", "ok", "healthy", "true", "1"}:
        return "online", reason
    if token in {"offline", "error", "unhealthy", "false", "0"}:
        return "offline", reason
    return None, reason


def _handle_bridge_availability(
    sidecar_url: str,
    status: str,
    *,
    base_topic: str = DEFAULT_MQTT_BASE_TOPIC,
    reason: str | None = None,
) -> None:
    observed_at = datetime.now(UTC).isoformat()
    bridge_available = True if status == "online" else False if status == "offline" else None
    for config_id, entry in list(registry.entries.items()):
        entry_url = device_sidecar_url(entry.get("sidecar_base_url")).rstrip("/")
        if entry_url != sidecar_url.rstrip("/") or _entry_base(entry) != base_topic:
            continue
        snapshot = registry.state_snapshots.get(config_id)
        current_state = snapshot.get("state") if isinstance(snapshot, dict) else {}
        if not isinstance(current_state, dict):
            current_state = {}
        if status == "online" and current_state.get("availability_status") == "online":
            update = {
                **current_state,
                "bridge_available": True,
                "bridge_availability_updated_at": observed_at,
                "availability_reason": None,
            }
        else:
            update = {
                **current_state,
                "connected": False,
                "availability": False if status == "offline" else None,
                "availability_status": "offline" if status == "offline" else "unknown",
                "availability_updated_at": observed_at,
                "bridge_available": bridge_available,
                "mqtt_sequence": None,
                "bridge_availability_updated_at": observed_at,
                "availability_reason": reason,
            }
        registry.update_state(config_id, update, device_id=entry["device_id"])


def _handle_mqtt_payload(
    subscription: ZigbeeMqttSubscription, payload: dict[str, Any], *,
    observations: tuple[SourceObservation, ...] = (),
) -> None:
    entry = registry.get(subscription.config_id)
    if entry is None or entry["device_id"] != subscription.device_id:
        return
    if entry.get("mqtt_topic") and subscription not in subscriptions_for_entry(entry):
        return
    if not payload or not matches_entry(payload, entry):
        return
    state_update = normalize_state_payload(payload)
    # Endpoint-specific observations may have no generic local state fields.
    if not state_update and (not observations or any(prop in payload for prop in STATE_FIELDS.values())):
        return
    current_snapshot = registry.state_snapshots.get(subscription.config_id)
    current_state = current_snapshot.get("state") if isinstance(current_snapshot, dict) else {}
    if not isinstance(current_state, dict):
        current_state = {}
    connected = state_update.get("connected", True)
    if current_state.get("bridge_available") is False and connected:
        return
    # The sidecar only supplies merged state. No envelope field, including
    # last_seen, establishes a sample time for an individual cached property.
    if (subscription.kind == "state" and connected
            and not any(payload.get(key) for key in ("stale", "retain", "retained"))
            and payload.get("connected", True) is True):
        for sample in observations:
            raw = payload.get(sample.property)
            if raw is not None and type(raw) is type(sample.value) and raw == sample.value:
                deliver_state_telemetry(entry, sample)
    if not state_update:
        return
    if current_state.get("availability_reason"):
        state_update["availability_reason"] = None
    semantic_update = _semantic_state(state_update)
    if semantic_update and all(current_state.get(key) == value for key, value in semantic_update.items()):
        registry.update_state(
            subscription.config_id,
            {**current_state, **state_update, "mqtt_topic": entry.get("mqtt_topic")},
            device_id=subscription.device_id,
        )
        return
    emit_security_transition_events(entry, current_state, state_update)
    registry.update_state(
        subscription.config_id,
        {
            **current_state,
            **state_update,
            "mqtt_topic": entry.get("mqtt_topic"),
        },
        device_id=subscription.device_id,
    )
    append_runtime_event(
        "device.state_changed",
        entry,
        {
            "topic": subscription.topic,
            "changed_capabilities": sorted(_semantic_state(state_update)),
        },
    )


def _semantic_state(value: dict[str, Any]) -> dict[str, Any]:
    ignored = {
        "last_seen_at",
        "availability_updated_at",
        "bridge_availability_updated_at",
        "mqtt_topic",
    }
    return {key: item for key, item in value.items() if key not in ignored}


def deliver_state_telemetry(entry: dict[str, Any], sample: SourceObservation) -> None:
    observed = parse_source_time(sample.measured_at)
    now = datetime.now(UTC)
    if observed is None or not now - MAX_OBSERVATION_AGE <= observed <= now:
        return
    metric = observation_metric(entry, sample)
    if metric is None:
        return
    device_id, capability, value = metric
    # Reserve before dispatch. Only proven non-delivery can reopen this instant.
    key = (entry["config_id"], device_id, capability)
    attempt = (observed, object())
    with _observation_lock:
        for old_key, (stamp, _) in list(_latest_observations.items()):
            if stamp < now - MAX_OBSERVATION_AGE:
                del _latest_observations[old_key]
        previous = _latest_observations.get(key)
        if previous and (observed < previous[0] or
                         (observed == previous[0] and previous[1] is not None)):
            return
        _latest_observations[key] = attempt
    _send_observation(entry, device_id, {capability: value}, observed.isoformat(), key, attempt)


def _send_observation(
    entry: dict[str, Any], device_id: str, metrics: dict[str, Any], timestamp: str,
    key: tuple[str, str, str], attempt: tuple[datetime, object],
) -> None:
    def release() -> None:
        with _observation_lock:
            if _latest_observations.get(key) is attempt:
                _latest_observations[key] = (attempt[0], None)

    def skipped(reason, context):
        release()
        _log_telemetry_skipped(reason, context)

    def failed(exc, context):
        if getattr(exc, "status_code", None) in (400, 401, 403, 404, 410, 422):
            release()
        _log_telemetry_error(exc, context)

    container_id = str(entry.get("container_id") or "").strip() or None
    config_id = str(entry.get("config_id") or "").strip() or None
    resolved_device_id = str(device_id or entry.get("device_id") or "").strip()
    if not resolved_device_id:
        return

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        thread = threading.Thread(
            target=_deliver_state_telemetry_from_thread,
            kwargs={
                "container_id": container_id,
                "config_id": config_id,
                "device_id": resolved_device_id,
                "metrics": metrics,
                "timestamp": timestamp,
                "on_skipped": skipped,
                "on_error": failed,
            },
            daemon=True,
        )
        thread.start()
        return

    schedule_telemetry_delivery(
        process_state=runtime.process_state,
        telemetry_client=telemetry,
        auth_context=runtime.auth,
        device_id=resolved_device_id,
        config_id=config_id,
        container_id=container_id,
        metrics=metrics,
        timestamp=timestamp,
        on_skipped=skipped,
        on_error=failed,
    )


def _deliver_state_telemetry_from_thread(
    *,
    container_id: str | None,
    config_id: str | None,
    device_id: str,
    metrics: dict[str, Any],
    timestamp: str,
    on_skipped,
    on_error,
) -> None:
    async def send() -> None:
        isolated_client = TelemetryClient(
            process_state=RuntimeProcessState(),
            core_base_url=telemetry.core_base_url,
            telemetry_path=telemetry.telemetry_path,
            timeout_seconds=telemetry.timeout_seconds,
        )
        await dispatch_telemetry_delivery(
            telemetry_client=isolated_client,
            auth_context=runtime.auth,
            device_id=device_id,
            config_id=config_id,
            container_id=container_id,
            metrics=metrics,
            timestamp=timestamp,
            on_skipped=on_skipped,
            on_error=on_error,
        )

    try:
        asyncio.run(send())
    except Exception as exc:  # noqa: BLE001 - delivery clients may raise provider exceptions
        _log_telemetry_error(exc, {"device_id": device_id, "container_id": container_id})


def _log_telemetry_skipped(reason: str, context: dict[str, Any]) -> None:
    logger.debug("zigbee_telemetry_skipped reason=%s context=%s", reason, context)


def _log_telemetry_error(exc: Exception, context: dict[str, Any]) -> None:
    logger.warning("zigbee_telemetry_delivery_failed error=%s context=%s", exc, context)
