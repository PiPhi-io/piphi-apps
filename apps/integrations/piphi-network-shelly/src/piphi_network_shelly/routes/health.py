from __future__ import annotations

from fastapi import APIRouter

from ..contract import ENDPOINTS, REQUIRED_ENDPOINTS
from ..settings import PROJECT_KIND
from ..state import registry, sessions, starter

router = APIRouter(tags=["health"])


@router.get("/health")
async def health():
    return starter.health_response(
        metadata={
            "active_configs": len(registry.ids()),
            "connected_configs": sum(session.connected for session in sessions.values()),
        }
    )


@router.get("/diagnostics")
async def diagnostics():
    return starter.diagnostics_response(
        diagnostics={
            "devices": [
                {
                    "config_fingerprint": __import__("hashlib").sha256(
                        str(entry["config_id"]).encode()
                    ).hexdigest()[:12],
                    "host_fingerprint": entry.get("host_fingerprint"),
                    "model": entry.get("model"),
                    "generation": entry.get("generation"),
                    "firmware": entry.get("firmware"),
                    "auth_enabled": entry.get("auth_enabled"),
                    "connected": sessions.get(str(entry["config_id"])).connected
                    if sessions.get(str(entry["config_id"]))
                    else False,
                    "notification_queue": {
                        "capacity": sessions[str(entry["config_id"])].queue.maxsize,
                        "depth": sessions[str(entry["config_id"])].queue.qsize(),
                        "saturations": sessions[str(entry["config_id"])].queue_saturations,
                        "dropped": sessions[str(entry["config_id"])].dropped_notifications,
                    }
                    if str(entry["config_id"]) in sessions
                    else None,
                }
                for entry in registry.entries.values()
            ],
            "recent_event_count": len(registry.recent_events),
            "kind": PROJECT_KIND,
            "contract": {
                "endpoints": ENDPOINTS,
                "required": REQUIRED_ENDPOINTS,
            },
        }
    )
