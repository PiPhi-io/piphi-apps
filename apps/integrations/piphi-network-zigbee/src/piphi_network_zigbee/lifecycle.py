from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan
from pydantic import ValidationError

from .persistence import load_entries, load_retired_ids, verify_managed_storage
from .schemas import DeviceConfig
from .state import (
    make_entry,
    pending_forgets,
    reconcile_mqtt_subscriptions,
    registry,
    runtime,
    stop_mqtt_subscriptions,
)


async def startup_sync(_runtime, _client) -> None:
    verify_managed_storage()
    retired = load_retired_ids()
    for config_id, entry in load_entries().items():
        if config_id in retired or config_id in pending_forgets:
            pending_forgets[config_id] = entry
            continue
        saved = entry.get("config", entry)
        if not isinstance(saved, dict):
            continue
        try:
            config = DeviceConfig.model_validate({**saved, "id": config_id, "config_id": config_id})
        except ValidationError:
            continue
        registry.set(config_id, make_entry(config))
    reconcile_mqtt_subscriptions()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        try:
            yield
        finally:
            stop_mqtt_subscriptions()
