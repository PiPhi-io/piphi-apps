from __future__ import annotations

from typing import Never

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


def command_risk(command: str) -> str:
    if command == "refresh":
        return "read_only"
    if command in BOUNDED_ADJUSTMENT_COMMANDS:
        return "bounded_adjustment"
    return "consequential"


def reject_write(command: str) -> Never:
    raise HTTPException(
        status_code=409,
        detail={
            "code": "live_write_unverified",
            "message": "ThinQ appliance writes are disabled pending provider qualification.",
            "risk": command_risk(command),
            "qualification": "unverified",
        },
    )
