from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ..state import capabilities, commands, registry, runtime_configs

router = APIRouter(tags=["entities"])


@router.get("/entities")
async def entities() -> dict[str, Any]:
    entries = list(registry.entries.values())
    runtime_entities = []
    for entry in entries:
        config_id = str(entry["config_id"])
        state = registry.state_snapshots.get(config_id, {}).get("state", {})
        config = runtime_configs.get(config_id)
        for component in state.get("components", []):
            key = component["key"]
            kind = component["type"]
            component_capabilities = ["connected", "available", "refresh"]
            for candidate in (
                "on",
                "input_state",
                "power_w",
                "voltage_v",
                "current_a",
                "energy_wh",
                "temperature_c",
            ):
                if candidate in component:
                    component_capabilities.append(candidate)
            available_commands = [{"id": "refresh", "label": "Refresh", "kind": "action"}]
            if kind == "switch" and config and component["channel"] in config.allowed_switches:
                component_capabilities.append("set_switch")
                available_commands.append(
                    {"id": "set_switch", "label": "Set switch", "kind": "action"}
                )
            runtime_entities.append(
                {
                    "id": f"{entry['device_id']}:{key}",
                    "name": f"{entry.get('alias') or entry['model']} {key}",
                    "config_id": config_id,
                    "device_id": entry["device_id"],
                    "entity_type": "switch" if kind == "switch" else "sensor",
                    "component": key,
                    "capabilities": component_capabilities,
                    "available_commands": available_commands,
                    "dashboard": {
                        "allowed_widgets": ["tile", "stat", "button"],
                        "default_widget": "tile",
                    },
                }
            )
    return {"entities": runtime_entities, "capabilities": capabilities, "commands": commands}
