from __future__ import annotations

from typing import Any

from fastapi import HTTPException


CONSEQUENTIAL_COMMANDS = frozenset(
    {
        "turn_on",
        "turn_off",
        "toggle",
        "set_mode",
        "set_target_temperature",
        "set_target_humidity",
        "set_course",
        "set_cook_mode",
        "start",
        "pause",
        "stop",
        "enable_power_save",
        "disable_power_save",
        "enable_eco_friendly",
        "disable_eco_friendly",
        "enable_express_mode",
        "disable_express_mode",
        "enable_express_fridge",
        "disable_express_fridge",
        "enable_rapid_freeze",
        "disable_rapid_freeze",
        "enable_sabbath_mode",
        "disable_sabbath_mode",
        "enable_remote_control",
        "disable_remote_control",
    }
)

BOUNDED_ADJUSTMENT_COMMANDS = frozenset({"set_brightness", "set_fan_speed"})
CERTIFIED_SIMULATOR_MAPPING = "thinqconnect-sdk-1.0.14-simulator-v1"


def command_risk(command: str) -> str:
    if command == "refresh":
        return "read_only"
    if command in BOUNDED_ADJUSTMENT_COMMANDS:
        return "bounded_adjustment"
    return "consequential"


def require_write_policy(
    *,
    command: str,
    device: dict[str, Any],
    latest_state: dict[str, Any],
) -> None:
    if command == "refresh":
        return
    if not device.get("simulation_mode"):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "live_write_unverified",
                "message": "ThinQ writes remain simulator-only until a provider-authorized model mapping is qualified.",
                "risk": command_risk(command),
                "qualification": "unverified",
            },
        )
    if latest_state.get("control_mapping_certification") != CERTIFIED_SIMULATOR_MAPPING:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "uncertified_control_mapping",
                "message": "The selected control mapping is not certified by a frozen simulator fixture.",
                "risk": command_risk(command),
            },
        )
    if latest_state.get("online") is not True:
        raise HTTPException(
            status_code=409,
            detail={"code": "precondition_failed", "precondition": "device_online"},
        )
