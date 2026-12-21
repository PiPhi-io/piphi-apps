from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI
from piphi_runtime_kit_python import (
    RuntimeConfigSnapshot,
    fetch_core_runtime_config_snapshot,
    resolve_runtime_config_snapshot_path,
    runtime_lifespan,
)

from .identity import matches_scope, provisioned_auth
from .schemas import DeviceConfig
from .state import (
    apply_config_snapshot,
    poll_access_points,
    refresh_locks,
    registry,
    restore_runtime_state,
    runtime,
)


async def startup_sync(runtime_context: Any, client: httpx.AsyncClient) -> None:
    owner, token = provisioned_auth()
    if not owner or not token or runtime_context.auth.resolve() != (owner, token):
        return

    # A second lifespan in the same process must also start from Core's working set.
    registry.entries.clear()
    registry.state_snapshots.clear()
    registry.recent_events.clear()
    refresh_locks.clear()
    runtime_context.process_state.current_generation = None

    await restore_runtime_state()
    # SDK 0.11.1 drops envelope extras during rehydrate. Check the same raw
    # document we apply, so conflicting aliases cannot disappear in conversion.
    path = resolve_runtime_config_snapshot_path(container_id=owner)
    try:
        raw = json.loads(await asyncio.to_thread(path.read_text, encoding="utf-8"))
    except (OSError, ValueError):
        raw = None
    if isinstance(raw, dict) and matches_scope(raw, owner):
        try:
            cached = RuntimeConfigSnapshot.model_validate(raw)
            await apply_config_snapshot(cached, restored=True, allow_unavailable=True)
        except ValueError:
            pass

    async def check_rows(response: httpx.Response) -> None:
        # Cached snapshot delivery may share this client during the startup GET.
        if response.request.method != "GET" or not response.is_success:
            return
        await response.aread()
        rows = response.json()
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not matches_scope(row, owner)
            or not isinstance(row.get("config_data"), dict)
            or not matches_scope(row["config_data"], owner)
            for row in rows
        ):
            raise ValueError("Invalid Core configuration scope")

    # Core rows also lose their envelope in the SDK's config_data projection.
    hooks = client.event_hooks["response"]
    hooks.append(check_rows)
    try:
        snapshot = await fetch_core_runtime_config_snapshot(
            runtime_context=runtime_context, client=client, config_model=DeviceConfig
        )
    except (httpx.HTTPError, OSError, TypeError, ValueError):
        return
    finally:
        hooks.remove(check_rows)
    if snapshot is not None:
        await apply_config_snapshot(snapshot, restored=True, allow_unavailable=True)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    owner, token = provisioned_auth()
    if not owner or not token:
        yield
        return
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        task = asyncio.create_task(poll_access_points())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
