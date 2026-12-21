from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
import httpx

from piphi_network_tapo_cameras import lifecycle
from piphi_network_tapo_cameras.schemas import DeviceConfig


@pytest.mark.anyio
async def test_startup_rehydrates_core_managed_configs(monkeypatch) -> None:
    apply_snapshot = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(type(lifecycle.config_sync), "apply_snapshot", apply_snapshot)
    rows = [{"config_id": "a", "config_data": {
        "id": "a", "host": "192.0.2.1", "username": "monitor", "password": "fixture",
    }}]
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=rows))
    async with httpx.AsyncClient(transport=transport) as client:
        await lifecycle.startup_sync(lifecycle.runtime, client)
    apply_snapshot.assert_awaited_once()
    call = apply_snapshot.await_args.kwargs
    assert call["snapshot"].container_id == "owned"
    assert isinstance(call["snapshot"].configs[0], DeviceConfig)
    assert call["apply_config"] is lifecycle.apply_config
    assert call["remove_config"] is lifecycle.remove_config
