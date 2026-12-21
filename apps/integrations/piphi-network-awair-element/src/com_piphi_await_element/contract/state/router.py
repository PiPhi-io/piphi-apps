import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from piphi_runtime_kit_python import RuntimeStateService

from com_piphi_await_element.contract.config import routes
from com_piphi_await_element.lib.store import get_primary_device, registry

router = APIRouter(tags=['state'])
state_service = RuntimeStateService(registry)


async def _refresh_all_devices() -> None:
    results = await asyncio.gather(
        *(routes.trigger_refresh(config_id) for config_id in registry.ids()),
        return_exceptions=True,
    )
    # Preserve the SDK's failed receipt after every peer has had a chance to refresh.
    for result in results:
        if isinstance(result, BaseException):
            raise result


def _at_response_time(state: dict[str, Any], now: str) -> dict[str, Any]:
    if not state.get("stale"):
        error = routes.observation_error(state.get("timestamp"), now)
        if error:
            return {**state, "stale": True, "error_category": error}
    return state


state_service.provide(_refresh_all_devices, source="Awair local API")


@router.get('/state')
async def get_state(
    device_id: str | None = Query(default=None),
    refresh: bool = Query(default=False),
    refresh_request_id: str | None = Query(default=None),
):
    if refresh:
        try:
            response = await state_service.response(
                refresh=True,
                refresh_request_id=refresh_request_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # Even a timed-out refresh returns cached entries from the SDK.
        now = routes._now()
        for entry in response["entries"].values():
            if "latest_state" in entry:
                entry["latest_state"] = _at_response_time(entry["latest_state"], now)
        return response

    resolved_config_id = None
    if device_id is None:
        primary_device = get_primary_device()
        if primary_device is None:
            raise HTTPException(status_code=404, detail='No configured device found')
        resolved_config_id = str(primary_device['config_id'])
    else:
        resolved_config_id = next(
            (key for key, entry in registry.entries.items() if entry.get("device_id") == device_id),
            device_id if registry.get(device_id) is not None else None,
        )
    if resolved_config_id is None:
        raise HTTPException(status_code=404, detail=f"No state available for device '{device_id}'")
    if resolved_config_id not in registry.state_snapshots and registry.get(resolved_config_id) is not None:
        await routes.trigger_refresh(resolved_config_id)
    latest_state = registry.state_snapshots.get(resolved_config_id)
    if latest_state is None:
        raise HTTPException(status_code=404, detail=f"No state available for device '{device_id}'")
    return {**latest_state, "state": _at_response_time(latest_state["state"], routes._now())}
