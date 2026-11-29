from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import build_local_event_record, build_runtime_identity, create_runtime_starter

from .contract import CAPABILITIES
from .schemas import DeviceConfig
from .service import NUTRuntimeService
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION

starter = create_runtime_starter(integration_id=INTEGRATION_ID, integration_name=INTEGRATION_NAME, version=INTEGRATION_VERSION)
runtime = starter.runtime
registry = starter.registry
telemetry = starter.telemetry_client
config_sync = starter.config_sync
capabilities = CAPABILITIES
commands: dict[str, Any] = {}


def append_runtime_event(event_type: str, device: dict[str, Any], payload: dict[str, Any] | None = None) -> dict[str, Any]:
    event = build_local_event_record(event_type=event_type, device=device, payload=payload or {}, source=INTEGRATION_ID, severity="info")
    registry.append_event(event)
    return event


nut_service = NUTRuntimeService(
    registry=registry, runtime=runtime, telemetry=telemetry, event_client=starter.event_client, record_event=registry.append_event,
)


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
    return {**identity, "host": config.host, "port": config.port, "alias": config.alias, "tls_policy": config.tls_policy}


async def apply_config(config: DeviceConfig) -> None:
    entry = make_entry(config)
    registry.set(config.id, entry)
    try:
        await nut_service.configure(config, entry)
    except Exception:
        registry.remove(config.id)
        raise


async def remove_config(config_id: str) -> bool:
    await nut_service.remove(config_id)
    return registry.remove(config_id) is not None


def get_entry_or_404(config_id: str) -> dict[str, Any]:
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="unknown configuration")
    return entry


async def refresh_all_state() -> None:
    for config_id in registry.ids():
        await nut_service.refresh(config_id)


starter.state.provide(refresh_all_state, source=INTEGRATION_ID)
