from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ..adb_sidecar_client import ADB_KEY_MAP
from ..contract import FALLBACK_ENTITY
from ..remote_v2_adapter import SAFE_SHORT_KEYS
from ..state import capabilities, commands, registry

router = APIRouter(tags=["entities"])


@router.get("/entities")
async def entities() -> dict[str, Any]:
    runtime_entities = []
    for entry in registry.entries.values():
        config = entry.get("config")
        keys = []
        if isinstance(config, dict) and config.get("enable_controls") is True:
            if entry.get("transport") == "adb":
                keys = sorted(ADB_KEY_MAP)
            elif entry.get("transport") == "remote_v2":
                keys = sorted(SAFE_SHORT_KEYS)

        available = []
        for item in FALLBACK_ENTITY["available_commands"]:
            if item["id"] == "refresh":
                available.append(item)
            elif item["id"] == "send_key" and keys:
                available.append({
                    **item,
                    "args_schema": {"key": {"type": "string", "required": True, "enum": keys}},
                })
        action_ids = {item["id"] for item in available}
        runtime_entities.append({
            "id": entry["device_id"],
            "name": entry.get("alias") or "Android TV",
            "config_id": entry["config_id"],
            "device_id": entry["device_id"],
            "entity_type": FALLBACK_ENTITY["entity_type"],
            "capabilities": [
                item
                for item in FALLBACK_ENTITY["capabilities"]
                if capabilities[item]["kind"] != "action" or item in action_ids
            ],
            "available_commands": available,
            "dashboard": FALLBACK_ENTITY["dashboard"],
        })
    return {"entities": runtime_entities, "capabilities": capabilities, "commands": commands}
