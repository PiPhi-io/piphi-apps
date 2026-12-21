from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from piphi_runtime_kit_python import (
    AutomationActionRequest,
    AutomationActionResult,
    AutomationRegistry,
    SQLiteAutomationIdempotencyStore,
    build_event_ingest_response,
)
from piphi_runtime_kit_python.fastapi import (
    dispatch_automation_action_from_fastapi,
    sync_runtime_auth_from_fastapi_request,
)

from ..mqtt_runtime import command_to_mqtt
from ..sidecar_client import (
    BindingRevoked,
    PublicationUnknown,
    SidecarUnavailable,
    Zigbee2MqttSidecarClient,
    device_sidecar_url,
)
from ..state import append_runtime_event, commands, mark_state_stale, registry, runtime
from ..zigbee_devices import available_commands_for

router = APIRouter(tags=["commands"])
_ledger_path = Path(
    os.getenv(
        "PIPHI_AUTOMATION_LEDGER_PATH",
        "/.piphinetwork/automation-actions.sqlite3",
    )
)
automation_registry = AutomationRegistry(
    idempotency_store=SQLiteAutomationIdempotencyStore(_ledger_path)
)


def _authority_failure(
    entry: dict[str, Any], action_request: AutomationActionRequest,
) -> AutomationActionResult | None:
    if action_request.device_id != entry.get("device_id"):
        return AutomationActionResult.failure("Zigbee target mismatch", metadata={"status_code": 409})
    if action_request.command != "refresh":
        if not entry.get("control_enabled"):
            return AutomationActionResult.failure(
                "Zigbee control is disabled for this device",
                metadata={"status_code": 403, "error": "control_disabled"},
            )
        if action_request.command not in set(entry.get("allowed_commands") or []):
            return AutomationActionResult.failure(
                "Zigbee command is not allow-listed for this device",
                metadata={"status_code": 403, "error": "command_not_allowlisted"},
            )
        if action_request.args.get("confirm") is not True:
            return AutomationActionResult.failure(
                "Zigbee controls require explicit confirmation",
                metadata={"status_code": 400, "error": "confirmation_required"},
            )

    if entry.get("exposes"):
        allowed_commands = {
            item["id"]
            for item in available_commands_for(
                list(entry.get("capabilities") or []),
                list(entry.get("exposes") or []),
                control_enabled=bool(entry.get("control_enabled")),
                allowed_commands=list(entry.get("allowed_commands") or []),
            )
        }
        if action_request.command not in allowed_commands:
            return AutomationActionResult.failure(
                f"{action_request.command} is not writable for this Zigbee device",
                metadata={"status_code": 400, "error": "command_not_writable"},
            )

    return None


def _matches_receipt(mqtt, command, dry_run, expected):
    if not isinstance(mqtt, dict) or mqtt.get("ok") is not True:
        return False
    if mqtt.get("topic") != expected["topic"] or mqtt.get("payload") != expected["payload"]:
        return False
    return (dry_run or command == "refresh") and mqtt.get("status") == (
        "planned" if dry_run else "published"
    )


def _publication_facts(mqtt, expected):
    """Project only validated facts, including from pre-upgrade 'confirmed' ledgers."""
    if not isinstance(mqtt, dict) or mqtt.get("status") not in ("published", "confirmed"):
        return None
    sequence = mqtt.get("published_sequence")
    generation = mqtt.get("binding_generation")
    if (type(sequence) is not int or sequence < 0
            or not isinstance(generation, str) or not generation.strip()
            or mqtt.get("topic") != expected["topic"] or mqtt.get("payload") != expected["payload"]):
        return None
    facts = {**expected, "status": "published", "binding_generation": generation,
             "published_sequence": sequence}
    observed = mqtt.get("observed_sequence")
    if type(observed) is int and observed > sequence and mqtt.get("observed") == expected["payload"]:
        facts.update(observed_sequence=observed, observed=expected["payload"])
    return facts


def _unknown_response(replayed: bool, facts: dict | None) -> JSONResponse:
    # Core treats 502 as retryable. A non-acknowledgement on 202 instead enters
    # its durable uncertain-delivery fence, without claiming the device acted.
    return JSONResponse(status_code=202, content={
        "ok": False, "outcome": "unknown", "effect_state": "unknown",
        "confirmation_pending": True, "retryable": False, "replayed": replayed,
        **({"mqtt": facts} if facts else {}),
    })


async def _execute_registered_command(
    action_request: AutomationActionRequest,
) -> AutomationActionResult:
    extras = action_request.model_extra or {}
    device_id = str(action_request.device_id or "demo-device")
    config_id = str(action_request.config_id or device_id)
    entry = registry.get(config_id)
    if entry is None:
        return AutomationActionResult.failure(
            "Unknown Zigbee target", metadata={"status_code": 404, "error": "unknown_target"},
        )
    failure = _authority_failure(entry, action_request)
    if failure:
        return failure
    dry_run = bool(extras.get("dry_run") or action_request.args.get("dry_run"))
    target = extras.get("target") if isinstance(extras.get("target"), dict) else {}
    intent = {
        "command": action_request.command, "device_id": device_id, "config_id": config_id,
        "entity_id": action_request.entity_id, "params": action_request.args,
        "target": target, "dry_run": dry_run,
    }

    def still_active() -> bool:
        if registry.get(config_id) is not entry or _authority_failure(entry, action_request):
            return False
        if not dry_run and (entry.get("latest_state") or {}).get("bridge_available") is False:
            raise SidecarUnavailable("Zigbee2MQTT bridge is offline")
        return True

    try:
        mqtt_command = command_to_mqtt(
            entry,
            action_request.command,
            action_request.args,
        )
        client = Zigbee2MqttSidecarClient(
            base_url=device_sidecar_url(entry.get("sidecar_base_url")),
        )
        if not still_active():
            raise BindingRevoked
        if action_request.command == "refresh" or dry_run:
            mqtt_result = await client.mqtt_publish(
                mqtt_command["topic"], mqtt_command["payload"], dry_run=dry_run
            )
        else:
            endpoint = next((
                str(item["endpoint"]) for item in entry.get("exposes") or []
                if item.get("property") in mqtt_command["payload"] and item.get("endpoint")
            ), None)
            mqtt_result = await client.mqtt_publish_confirmed(
                mqtt_command["topic"],
                mqtt_command["payload"],
                dry_run=dry_run,
                timeout_seconds=5.0,
                still_active=still_active,
                expected_ieee=entry["device_id"],
                expected_endpoint=endpoint,
            )
        if not still_active():
            raise BindingRevoked
        if not dry_run and action_request.command != "refresh":
            facts = _publication_facts(mqtt_result, mqtt_command)
            if not facts:
                raise PublicationUnknown("Missing publication evidence")
            return AutomationActionResult.failure(
                "MQTT publication acknowledged; device effect unknown", retryable=False,
                metadata={"outcome": "unknown", "intent": intent, "mqtt": facts},
            )
        if not _matches_receipt(mqtt_result, action_request.command, dry_run, mqtt_command):
            raise SidecarUnavailable("Zigbee2MQTT did not accept the command")
    except BindingRevoked:
        return AutomationActionResult.failure(
            "Zigbee binding changed during command", metadata={"status_code": 409}
        )
    except ValueError as exc:
        return AutomationActionResult.failure(
            str(exc),
            metadata={"status_code": 400},
        )
    except PublicationUnknown as exc:
        if registry.get(config_id) is entry:
            mark_state_stale(config_id, entry, "publication_unknown")
        if action_request.command == "refresh" or dry_run:
            return AutomationActionResult.failure(
                str(exc), retryable=False, metadata={"status_code": 502},
            )
        return AutomationActionResult.failure(
            str(exc), retryable=False,
            metadata={"outcome": "unknown", "intent": intent,
                      "mqtt": _publication_facts(exc.published, mqtt_command)},
        )
    except SidecarUnavailable as exc:
        mark_state_stale(config_id, entry, "sidecar_unavailable")
        return AutomationActionResult.failure(
            str(exc), retryable=True, metadata={"status_code": 502},
        )

    event = append_runtime_event(
        "zigbee.command.completed",
        entry,
        {
            "command": action_request.command,
            "device_id": device_id,
            "entity_id": action_request.entity_id,
            "args": action_request.args,
            "target": target,
            "mqtt": mqtt_result,
        },
    )
    response = build_event_ingest_response(event)
    response_payload = response.model_dump() if hasattr(response, "model_dump") else dict(response)
    return AutomationActionResult.success(
        {
            **response_payload,
            **intent,
            "ok": True,
            "contract_version": extras.get("contract_version"),
            "mqtt": mqtt_result,
        }
    )


for _command_name in sorted(commands):
    automation_registry.action(_command_name)(_execute_registered_command)


@router.post("/command")
async def command(payload: dict[str, Any], request: Request):
    sync_runtime_auth_from_fastapi_request(runtime, request)
    command_name = str(payload.get("command") or payload.get("capability_id") or "").strip()
    if not command_name:
        raise HTTPException(status_code=400, detail="Missing command")
    if command_name not in commands:
        raise HTTPException(status_code=400, detail=f"Unsupported command: {command_name}")

    target = payload.get("target") if isinstance(payload.get("target"), dict) else {}
    device_id = str(payload.get("device_id") or target.get("device_id") or "demo-device")
    config_id = str(payload.get("config_id") or target.get("config_id") or device_id)
    requirements = payload.get("capability_requirements", [])
    if not isinstance(requirements, list):
        raise HTTPException(status_code=400, detail="Capability requirements must be a list")
    supported = {command_name, f"action.{command_name}"}
    if command_name == "refresh":
        supported.add("device.refresh")
    requested_capabilities = [
        str(item).strip()
        for item in [payload.get("capability"), payload.get("capability_id"), *requirements]
        if str(item or "").strip()
    ]
    unsupported_capability = next(
        (
            capability
            for capability in requested_capabilities
            if capability not in supported
        ),
        None,
    )
    if unsupported_capability:
        raise HTTPException(
            status_code=400,
            detail={
                "ok": False,
                "error": "unsupported_capability",
                "message": f"This runtime does not support capability {unsupported_capability}",
            },
        )
    params = payload.get("params") or payload.get("args") or {}
    if not isinstance(params, dict):
        raise HTTPException(status_code=400, detail="Command params must be an object.")
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown Zigbee target")
    if any(
        source.get(field) is not None and str(source[field]) != expected
        for source in (payload, target)
        for field, expected in (("config_id", config_id), ("device_id", entry["device_id"]))
    ):
        raise HTTPException(status_code=409, detail="Zigbee target mismatch")
    device_id = entry["device_id"]
    if any("dry_run" in source and type(source["dry_run"]) is not bool for source in (payload, params)):
        raise HTTPException(status_code=400, detail="dry_run must be boolean")
    dry_run = bool(payload.get("dry_run") or params.get("dry_run"))
    normalized_payload = {
        **payload,
        "command": command_name,
        "config_id": config_id,
        "device_id": device_id,
        "args": params,
    }
    # The automation ledger can replay a success without entering the action handler.
    check = AutomationActionRequest(
        command=command_name, device_id=device_id, config_id=config_id, args=params,
    )
    failure = _authority_failure(entry, check)
    if failure:
        raise HTTPException(status_code=failure.metadata["status_code"], detail=failure.error)
    try:
        expected = command_to_mqtt(entry, command_name, params)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    result = await dispatch_automation_action_from_fastapi(
        automation_registry,
        request,
        normalized_payload,
    )
    if not result.ok:
        if result.metadata.get("outcome") == "unknown":
            intent = result.metadata.get("intent")
            if intent is not None and intent != {
                "command": command_name, "config_id": config_id, "device_id": device_id,
                "entity_id": payload.get("entity_id"), "target": target,
                "params": params, "dry_run": dry_run,
            }:
                raise HTTPException(status_code=409, detail="Stored Zigbee command does not match")
            stored = result.metadata.get("mqtt")
            facts = _publication_facts(stored, expected)
            if stored and not facts:
                raise HTTPException(status_code=409, detail="Stored Zigbee command does not match")
            return _unknown_response(result.replayed, facts)
        raise HTTPException(
            status_code=int(result.metadata.get("status_code") or 503),
            detail=result.error,
        )
    # Older ledgers can contain outer successes for unreachable MQTT requests.
    # Reject those records without deleting the key or resending a command.
    if registry.get(config_id) is not entry or _authority_failure(entry, check):
        raise HTTPException(status_code=409, detail="Zigbee binding changed")
    if result.replayed:
        mqtt = result.result.get("mqtt")
        if not isinstance(mqtt, dict) or mqtt.get("ok") is not True:
            raise HTTPException(status_code=502, detail="Stored MQTT request did not succeed")
        if (
            result.result.get("command") != command_name
            or result.result.get("config_id") != config_id
            or result.result.get("device_id") != device_id
            or result.result.get("entity_id") != payload.get("entity_id")
            or result.result.get("target") != target
            or result.result.get("params") != params
            or result.result.get("dry_run") is not dry_run
            or mqtt.get("topic") != expected["topic"] or mqtt.get("payload") != expected["payload"]
        ):
            raise HTTPException(status_code=409, detail="Stored Zigbee command does not match")
        if not dry_run and command_name != "refresh":
            return _unknown_response(True, _publication_facts(mqtt, expected))
        if not _matches_receipt(mqtt, command_name, dry_run, expected):
            raise HTTPException(status_code=409, detail="Stored Zigbee command does not match")
    return {**result.result, "replayed": result.replayed}
