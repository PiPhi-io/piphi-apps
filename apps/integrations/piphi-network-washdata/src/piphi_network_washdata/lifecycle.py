import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from piphi_runtime_kit_python import (
    build_runtime_auth_headers,
    runtime_lifespan,
    shutdown_background_tasks,
)
from piphi_runtime_kit_python.runtime.config_sync import CORE_RUNTIME_CONFIG_FETCH_PATH

from . import state
from .routes.config import sync_config
from .runtime_auth import CORE_URL, Owner, ScopedSnapshot, check_config, provisioned, scoped_json


async def _reset() -> None:
    await shutdown_background_tasks(state.runtime.process_state, grace_period_seconds=0)
    state.runtime.process_state.background_tasks.clear()
    state.runtime.auth.container_id = state.runtime.auth.internal_token = ""
    state.runtime.set_current_generation(None)
    state.registry.entries.clear()
    state.registry.state_snapshots.clear()
    state.registry.recent_events.clear()
    state.runtime_data = state.RuntimeData()
    state.store = None


def _snapshot(raw: bytes, owner: Owner) -> ScopedSnapshot:
    rows = scoped_json(raw, owner)
    if not isinstance(rows, list):
        raise TypeError("Invalid Core response")
    configs = []
    generations = set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("config_data"), dict)
            or row.get("active", True) is not True
            or not isinstance(row.get("config_id"), str)
        ):
            raise ValueError("Invalid Core configuration")
        key = check_config(row, owner, row["config_id"])
        check_config(row["config_data"], owner, key)
        configs.append(
            {**row["config_data"], "id": key, "config_id": key, "container_id": owner.container}
        )
        generation = row.get("runtime_delivery", {}).get("desired_generation")
        if generation is not None and (type(generation) is not int or generation < 0):
            raise ValueError("Invalid generation")
        generations.add(generation)
    if len(generations) > 1:
        raise ValueError("Inconsistent generation")
    return ScopedSnapshot.model_validate(
        {
            "container_id": owner.container,
            "configs": configs,
            "generation": next(iter(generations), None),
        }
    )


async def startup_sync(runtime_context, client) -> None:
    await _reset()
    try:
        owner = provisioned()
    except HTTPException:
        return
    # Mounted snapshots may contain credentials and generations from an old owner.
    try:
        response = await client.get(
            CORE_URL + CORE_RUNTIME_CONFIG_FETCH_PATH,
            params={"container_id": owner.container},
            headers=build_runtime_auth_headers(
                container_id=owner.container, internal_token=owner.token
            ),
            timeout=10.0,
            follow_redirects=False,
        )
        if response.status_code != 200:
            return
        snapshot = _snapshot(response.content, owner)
        state.require_owner(owner)
        runtime_context.auth.update(container_id=owner.container, internal_token=owner.token)
        await sync_config(snapshot)
    except Exception:  # noqa: BLE001 - boot remains available for an authenticated Core push.
        logging.getLogger(__name__).warning("Core configuration restore failed")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    try:
        try:
            provisioned()
        except HTTPException:
            await _reset()
            yield
            return
        async with runtime_lifespan(state.runtime, on_startup=startup_sync):
            try:
                state.require_owner()
            except HTTPException:
                yield
                return
            task = asyncio.create_task(state.poll_sources())
            try:
                yield
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    finally:
        await _reset()
