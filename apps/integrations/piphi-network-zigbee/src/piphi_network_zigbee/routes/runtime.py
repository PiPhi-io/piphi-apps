from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from ..contract import ENDPOINTS, REQUIRED_ENDPOINTS
from ..mqtt_runtime import matches_entry, normalize_state_payload, valid_device_topic
from ..security import redact
from ..settings import (
    INTEGRATION_ID,
    INTEGRATION_NAME,
    INTEGRATION_VERSION,
    PROJECT_DOMAIN,
    PROJECT_KIND,
    PROJECT_PRESET,
)
from ..sidecar_client import (
    SidecarUnavailable,
    TopicScopeDenied,
    Zigbee2MqttSidecarClient,
    continuous_replay,
    device_sidecar_url,
    fresh_messages,
    journal_cursor,
)
from ..state import mark_state_stale, mqtt_subscription_snapshot, registry, starter, subscriber_for

router = APIRouter(tags=["runtime"])


@router.get("/state")
async def state(
    refresh: bool = Query(default=False),
    refresh_request_id: str | None = Query(default=None),
) -> dict[str, Any]:
    try:
        state_payload = await starter.state.response(
            refresh=refresh,
            refresh_request_id=refresh_request_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return redact({
        **state_payload,
        "summary": {
            "active_config_count": len(registry.ids()),
            "recent_event_count": len(registry.recent_events),
        },
        "entries": registry.entries,
        "state_snapshots": registry.state_snapshots,
        "mqtt_subscriptions": mqtt_subscription_snapshot(),
    })


async def _refresh_mqtt_state(*, dry_run: bool = False) -> None:
    if dry_run:
        return
    denied = None
    refreshed = False
    polled = set()
    for config_id, entry in list(registry.entries.items()):
        topic = str(entry.get("mqtt_topic") or "").strip()
        if not topic or not valid_device_topic(entry):
            continue
        previous = entry.get("latest_state")
        after = (previous or {}).get("mqtt_sequence")
        try:
            subscriber = subscriber_for(entry)
            if subscriber is not None:
                if subscriber not in polled:
                    polled.add(subscriber)
                    await subscriber.refresh()
                    refreshed = True
                continue
            result = await Zigbee2MqttSidecarClient(
                base_url=device_sidecar_url(entry.get("sidecar_base_url"))
            ).mqtt_messages([topic], after_sequence=after or 0)
            cursor = journal_cursor(result)
            # The first replay is history, not evidence of a currently online device.
            messages = []
            generation = result.get("binding_generation")
            journal_id = result.get("journal_id")
            if previous and continuous_replay(
                result, after, previous.get("mqtt_generation"), previous.get("mqtt_journal_id"),
            ):
                messages = list(fresh_messages(result, [topic], after))
            refreshed = True
        except SidecarUnavailable as exc:
            scope_denied = isinstance(exc, TopicScopeDenied)
            if registry.get(config_id) is entry and entry.get("latest_state") is previous:
                mark_state_stale(config_id, entry, "topic_denied" if scope_denied else "sidecar_unavailable")
            if scope_denied:
                denied = exc
                continue
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if registry.get(config_id) is not entry or entry.get("latest_state") is not previous:
            continue
        current = previous or {}
        # Reports can be partial. Normalize each independently before committing
        # the local snapshot and cursor together; the merge is not a measurement.
        update = {}
        if current.get("bridge_available") is not False:
            for message in messages:
                payload = message.get("payload")
                if isinstance(payload, dict) and matches_entry(payload, entry):
                    update.update(normalize_state_payload(payload))
        if not update:
            mark_state_stale(
                config_id, entry, "no_fresh_state", cursor=cursor,
                generation=generation, journal_id=journal_id,
            )
            continue
        registry.update_state(
            config_id, {**current, **update, "availability_reason": None,
                        "mqtt_topic": topic, "mqtt_sequence": cursor,
                        "mqtt_generation": generation, "mqtt_journal_id": journal_id},
            device_id=entry["device_id"],
        )
    if denied and not refreshed:
        raise HTTPException(status_code=502, detail=str(denied)) from denied


starter.state.provide(_refresh_mqtt_state, source=INTEGRATION_ID)


@router.get("/contract")
async def contract() -> dict[str, Any]:
    return {
        "integration_id": INTEGRATION_ID,
        "name": INTEGRATION_NAME,
        "version": INTEGRATION_VERSION,
        "kind": PROJECT_KIND,
        "preset": PROJECT_PRESET,
        "domain": PROJECT_DOMAIN,
        "endpoints": ENDPOINTS,
        "required": REQUIRED_ENDPOINTS,
    }
