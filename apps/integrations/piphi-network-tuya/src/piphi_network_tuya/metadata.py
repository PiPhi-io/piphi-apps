from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from .contract import (
    AIR_PURIFIER_FALLBACK_ENTITY,
    CLIMATE_FALLBACK_ENTITY,
    COMMANDS,
    COVER_FALLBACK_ENTITY,
    ENDPOINTS,
    FAN_FALLBACK_ENTITY,
    HUMIDIFIER_FALLBACK_ENTITY,
    LIGHT_FALLBACK_ENTITY,
    PLUG_FALLBACK_ENTITY,
    REQUIRED_ENDPOINTS,
    capabilities_for_commands,
)


def _load_static(filename: str) -> dict[str, Any]:
    package = Path(__file__).resolve().parent
    # Wheels bundle publisher files inside the package; source builds use src/.
    bundled = package / filename
    path = bundled if bundled.is_file() else package.parent / filename
    return json.loads(path.read_text(encoding="utf-8"))


def load_manifest() -> dict[str, Any]:
    return _load_static("manifest.json")


def load_behaviors() -> dict[str, Any]:
    return _load_static("behaviors.json")


def _connected_condition(label_prefix: str) -> dict[str, Any]:
    return {
        "id": "connected",
        "label": f"{label_prefix} is connected",
        "type": "boolean",
        "capability": "sensor.connected",
        "operators": ["eq", "neq"],
        "runtime": {
            "source": "state",
            "field": "connected",
            "operator": "eq",
        },
    }


def _power_state_condition(label_prefix: str) -> dict[str, Any]:
    return {
        "id": "power_state",
        "label": f"{label_prefix} power state",
        "type": "boolean",
        "capability": "sensor.power",
        "operators": ["eq", "neq"],
        "runtime": {
            "source": "state",
            "field": "power",
            "operator": "eq",
        },
    }


def build_manifest() -> dict[str, Any]:
    """Project the publisher manifest for runtime clients, never for release writes."""
    manifest = load_manifest()
    for key in ("deployment_review", "deployment_options"):
        manifest.pop(key, None)
    # Writes stay unpublished until a model has a certified command mapping.
    commands = {"refresh": COMMANDS["refresh"]}
    runtime_contract = {
        "api": {"required": REQUIRED_ENDPOINTS, "endpoints": ENDPOINTS},
        "capabilities": capabilities_for_commands(commands),
        "commands": commands,
        "entities": [
            PLUG_FALLBACK_ENTITY,
            LIGHT_FALLBACK_ENTITY,
            FAN_FALLBACK_ENTITY,
            COVER_FALLBACK_ENTITY,
            CLIMATE_FALLBACK_ENTITY,
            HUMIDIFIER_FALLBACK_ENTITY,
            AIR_PURIFIER_FALLBACK_ENTITY,
        ],
    }
    manifest.update(deepcopy(runtime_contract))
    return manifest


def build_behaviors() -> dict[str, Any]:
    payload = {
        "devices": [
            {
                "id": "tuya_plug",
                "name": "Tuya plug",
                "description": "Local Tuya smart plug or outlet controlled over the LAN with TinyTuya.",
                "deviceClass": "outlet",
                "entityType": "switch",
                "capabilities": [
                    "connected",
                    "power",
                    "current_ma",
                    "power_w",
                    "voltage_v",
                    "refresh",
                    "turn_on",
                    "turn_off",
                ],
                "conditions": [
                    _connected_condition("Plug"),
                    _power_state_condition("Plug"),
                    {
                        "id": "power_draw",
                        "label": "Power draw",
                        "type": "number",
                        "params": [
                            {
                                "name": "watts",
                                "label": "Watts",
                                "type": "number",
                                "required": True,
                                "unit": "W",
                            }
                        ],
                        "capability": "sensor.power_w",
                        "operators": [">", ">=", "<", "<=", "eq"],
                        "runtime": {
                            "source": "state",
                            "field": "power_w",
                            "operator": ">",
                        },
                    },
                ],
                "actions": [
                    {"id": "turn_on", "label": "Turn on", "command": "turn_on"},
                    {"id": "turn_off", "label": "Turn off", "command": "turn_off"},
                    {"id": "refresh", "label": "Refresh", "command": "refresh"},
                ],
            },
            {
                "id": "tuya_light",
                "name": "Tuya light",
                "description": "Local Tuya bulb or light strip with brightness, color temperature, and RGB controls.",
                "deviceClass": "light",
                "entityType": "light",
                "capabilities": [
                    "connected",
                    "power",
                    "mode",
                    "brightness_percent",
                    "color_temp_percent",
                    "color_value",
                    "refresh",
                    "turn_on",
                    "turn_off",
                    "set_brightness",
                    "set_color_temp",
                    "set_color_rgb",
                    "set_mode",
                ],
                "conditions": [
                    _connected_condition("Light"),
                    _power_state_condition("Light"),
                    {
                        "id": "brightness",
                        "label": "Brightness",
                        "type": "number",
                        "params": [
                            {
                                "name": "percent",
                                "label": "Brightness %",
                                "type": "number",
                                "required": True,
                                "unit": "%",
                            }
                        ],
                        "capability": "sensor.brightness_percent",
                        "operators": [">", ">=", "<", "<=", "eq"],
                        "runtime": {
                            "source": "state",
                            "field": "brightness_percent",
                            "operator": ">",
                        },
                    },
                    {
                        "id": "mode_equals",
                        "label": "Light mode",
                        "type": "text",
                        "params": [
                            {
                                "name": "mode",
                                "label": "Mode",
                                "type": "text",
                                "required": True,
                            }
                        ],
                        "capability": "sensor.mode",
                        "operators": ["eq", "neq"],
                        "runtime": {
                            "source": "state",
                            "field": "mode",
                            "operator": "eq",
                        },
                    },
                ],
                "actions": [
                    {"id": "turn_on", "label": "Turn on", "command": "turn_on"},
                    {"id": "turn_off", "label": "Turn off", "command": "turn_off"},
                    {
                        "id": "set_brightness",
                        "label": "Set brightness",
                        "command": "set_brightness",
                    },
                    {
                        "id": "set_color_temp",
                        "label": "Set color temperature",
                        "command": "set_color_temp",
                    },
                    {
                        "id": "set_color_rgb",
                        "label": "Set RGB color",
                        "command": "set_color_rgb",
                    },
                    {
                        "id": "set_mode",
                        "label": "Set mode",
                        "command": "set_mode",
                    },
                    {"id": "refresh", "label": "Refresh", "command": "refresh"},
                ],
            },
            {
                "id": "tuya_fan",
                "name": "Tuya fan",
                "description": "Local Tuya fan with power, speed, oscillation, and optional mode controls.",
                "deviceClass": "fan",
                "entityType": "fan",
                "capabilities": [
                    "connected",
                    "power",
                    "fan_speed_percent",
                    "oscillating",
                    "mode",
                    "refresh",
                    "turn_on",
                    "turn_off",
                ],
                "conditions": [
                    _connected_condition("Fan"),
                    _power_state_condition("Fan"),
                    {
                        "id": "fan_speed",
                        "label": "Fan speed",
                        "type": "number",
                        "params": [
                            {
                                "name": "percent",
                                "label": "Speed %",
                                "type": "number",
                                "required": True,
                                "unit": "%",
                            }
                        ],
                        "capability": "sensor.fan_speed_percent",
                        "operators": [">", ">=", "<", "<=", "eq"],
                        "runtime": {
                            "source": "state",
                            "field": "fan_speed_percent",
                            "operator": ">",
                        },
                    },
                    {
                        "id": "oscillating",
                        "label": "Fan is oscillating",
                        "type": "boolean",
                        "capability": "sensor.oscillating",
                        "operators": ["eq", "neq"],
                        "runtime": {
                            "source": "state",
                            "field": "oscillating",
                            "operator": "eq",
                        },
                    },
                    {
                        "id": "mode_equals",
                        "label": "Fan mode",
                        "type": "text",
                        "params": [
                            {
                                "name": "mode",
                                "label": "Mode",
                                "type": "text",
                                "required": True,
                            }
                        ],
                        "capability": "sensor.mode",
                        "operators": ["eq", "neq"],
                        "runtime": {
                            "source": "state",
                            "field": "mode",
                            "operator": "eq",
                        },
                    },
                ],
                "actions": [
                    {"id": "turn_on", "label": "Turn on", "command": "turn_on"},
                    {"id": "turn_off", "label": "Turn off", "command": "turn_off"},
                    {"id": "refresh", "label": "Refresh", "command": "refresh"},
                ],
            },
            {
                "id": "tuya_cover",
                "name": "Tuya cover",
                "description": "Local Tuya curtain, blind, or shade with open, close, stop, and optional position controls.",
                "deviceClass": "cover",
                "entityType": "cover",
                "capabilities": [
                    "connected",
                    "position_percent",
                    "motion_state",
                    "refresh",
                ],
                "conditions": [
                    _connected_condition("Cover"),
                    {
                        "id": "position",
                        "label": "Cover position",
                        "type": "number",
                        "params": [
                            {
                                "name": "percent",
                                "label": "Position %",
                                "type": "number",
                                "required": True,
                                "unit": "%",
                            }
                        ],
                        "capability": "sensor.position_percent",
                        "operators": [">", ">=", "<", "<=", "eq"],
                        "runtime": {
                            "source": "state",
                            "field": "position_percent",
                            "operator": ">",
                        },
                    },
                    {
                        "id": "motion_state",
                        "label": "Cover motion state",
                        "type": "text",
                        "params": [
                            {
                                "name": "motion_state",
                                "label": "Motion state",
                                "type": "text",
                                "required": True,
                            }
                        ],
                        "capability": "sensor.motion_state",
                        "operators": ["eq", "neq"],
                        "runtime": {
                            "source": "state",
                            "field": "motion_state",
                            "operator": "eq",
                        },
                    },
                ],
                "actions": [
                    {"id": "refresh", "label": "Refresh", "command": "refresh"},
                ],
            },
            {
                "id": "tuya_climate",
                "name": "Tuya climate",
                "description": "Local Tuya thermostat or climate device with target temperature, current temperature, power, and optional mode controls.",
                "deviceClass": "climate",
                "entityType": "climate",
                "capabilities": [
                    "connected",
                    "power",
                    "mode",
                    "temperature_c",
                    "target_temperature_c",
                    "refresh",
                ],
                "conditions": [
                    _connected_condition("Climate device"),
                    _power_state_condition("Climate"),
                    {
                        "id": "current_temperature",
                        "label": "Current temperature",
                        "type": "number",
                        "params": [
                            {
                                "name": "temperature_c",
                                "label": "Temperature °C",
                                "type": "number",
                                "required": True,
                                "unit": "C",
                            }
                        ],
                        "capability": "sensor.temperature_c",
                        "operators": [">", ">=", "<", "<=", "eq"],
                        "runtime": {
                            "source": "state",
                            "field": "temperature_c",
                            "operator": ">",
                        },
                    },
                    {
                        "id": "target_temperature",
                        "label": "Target temperature",
                        "type": "number",
                        "params": [
                            {
                                "name": "target_temperature_c",
                                "label": "Target temperature °C",
                                "type": "number",
                                "required": True,
                                "unit": "C",
                            }
                        ],
                        "capability": "sensor.target_temperature_c",
                        "operators": [">", ">=", "<", "<=", "eq"],
                        "runtime": {
                            "source": "state",
                            "field": "target_temperature_c",
                            "operator": ">",
                        },
                    },
                    {
                        "id": "mode_equals",
                        "label": "Climate mode",
                        "type": "text",
                        "params": [
                            {
                                "name": "mode",
                                "label": "Mode",
                                "type": "text",
                                "required": True,
                            }
                        ],
                        "capability": "sensor.mode",
                        "operators": ["eq", "neq"],
                        "runtime": {
                            "source": "state",
                            "field": "mode",
                            "operator": "eq",
                        },
                    },
                ],
                "actions": [
                    {"id": "refresh", "label": "Refresh", "command": "refresh"},
                ],
            },
            {
                "id": "tuya_humidifier",
                "name": "Tuya humidifier",
                "description": "Local Tuya humidifier or diffuser with target humidity, current humidity, power, and optional mode controls.",
                "deviceClass": "humidifier",
                "entityType": "humidifier",
                "capabilities": [
                    "connected",
                    "power",
                    "mode",
                    "humidity_percent",
                    "target_humidity_percent",
                    "refresh",
                    "turn_on",
                    "turn_off",
                ],
                "conditions": [
                    _connected_condition("Humidifier"),
                    _power_state_condition("Humidifier"),
                    {
                        "id": "current_humidity",
                        "label": "Current humidity",
                        "type": "number",
                        "params": [
                            {
                                "name": "humidity_percent",
                                "label": "Humidity %",
                                "type": "number",
                                "required": True,
                                "unit": "%",
                            }
                        ],
                        "capability": "sensor.humidity_percent",
                        "operators": [">", ">=", "<", "<=", "eq"],
                        "runtime": {
                            "source": "state",
                            "field": "humidity_percent",
                            "operator": ">",
                        },
                    },
                    {
                        "id": "target_humidity",
                        "label": "Target humidity",
                        "type": "number",
                        "params": [
                            {
                                "name": "target_humidity_percent",
                                "label": "Target humidity %",
                                "type": "number",
                                "required": True,
                                "unit": "%",
                            }
                        ],
                        "capability": "sensor.target_humidity_percent",
                        "operators": [">", ">=", "<", "<=", "eq"],
                        "runtime": {
                            "source": "state",
                            "field": "target_humidity_percent",
                            "operator": ">",
                        },
                    },
                    {
                        "id": "mode_equals",
                        "label": "Humidifier mode",
                        "type": "text",
                        "params": [
                            {
                                "name": "mode",
                                "label": "Mode",
                                "type": "text",
                                "required": True,
                            }
                        ],
                        "capability": "sensor.mode",
                        "operators": ["eq", "neq"],
                        "runtime": {
                            "source": "state",
                            "field": "mode",
                            "operator": "eq",
                        },
                    },
                ],
                "actions": [
                    {"id": "turn_on", "label": "Turn on", "command": "turn_on"},
                    {"id": "turn_off", "label": "Turn off", "command": "turn_off"},
                    {"id": "refresh", "label": "Refresh", "command": "refresh"},
                ],
            },
            {
                "id": "tuya_air_purifier",
                "name": "Tuya air purifier",
                "description": "Local Tuya air purifier with power, optional speed and mode controls, and optional air quality readings.",
                "deviceClass": "air_purifier",
                "entityType": "air_purifier",
                "capabilities": [
                    "connected",
                    "power",
                    "mode",
                    "fan_speed_percent",
                    "air_quality_index",
                    "refresh",
                    "turn_on",
                    "turn_off",
                ],
                "conditions": [
                    _connected_condition("Air purifier"),
                    _power_state_condition("Air purifier"),
                    {
                        "id": "fan_speed",
                        "label": "Purifier fan speed",
                        "type": "number",
                        "params": [
                            {
                                "name": "percent",
                                "label": "Speed %",
                                "type": "number",
                                "required": True,
                                "unit": "%",
                            }
                        ],
                        "capability": "sensor.fan_speed_percent",
                        "operators": [">", ">=", "<", "<=", "eq"],
                        "runtime": {
                            "source": "state",
                            "field": "fan_speed_percent",
                            "operator": ">",
                        },
                    },
                    {
                        "id": "air_quality",
                        "label": "Air quality index",
                        "type": "number",
                        "params": [
                            {
                                "name": "aqi",
                                "label": "AQI",
                                "type": "number",
                                "required": True,
                                "unit": "AQI",
                            }
                        ],
                        "capability": "sensor.air_quality_index",
                        "operators": [">", ">=", "<", "<=", "eq"],
                        "runtime": {
                            "source": "state",
                            "field": "air_quality_index",
                            "operator": ">",
                        },
                    },
                    {
                        "id": "mode_equals",
                        "label": "Purifier mode",
                        "type": "text",
                        "params": [
                            {
                                "name": "mode",
                                "label": "Mode",
                                "type": "text",
                                "required": True,
                            }
                        ],
                        "capability": "sensor.mode",
                        "operators": ["eq", "neq"],
                        "runtime": {
                            "source": "state",
                            "field": "mode",
                            "operator": "eq",
                        },
                    },
                ],
                "actions": [
                    {"id": "turn_on", "label": "Turn on", "command": "turn_on"},
                    {"id": "turn_off", "label": "Turn off", "command": "turn_off"},
                    {"id": "refresh", "label": "Refresh", "command": "refresh"},
                ],
            },
        ]
    }
    for device in payload["devices"]:
        device["actions"] = [
            action for action in device.get("actions", []) if action.get("id") == "refresh"
        ]
        device["capabilities"] = [
            capability
            for capability in device.get("capabilities", [])
            if capability not in {
                "turn_on",
                "turn_off",
                "set_brightness",
                "set_color_temp",
                "set_color_rgb",
                "set_mode",
            }
        ]
    return payload
