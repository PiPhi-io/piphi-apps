from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from piphi_runtime_kit_python import RuntimeAuthContext

from piphi_network_daikin_onecta import lifecycle
from piphi_network_daikin_onecta.schemas import DeviceConfig


@pytest.mark.anyio
async def test_startup_rehydrates_core_managed_oauth_configs(monkeypatch) -> None:
    apply_snapshot = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(
        lifecycle, "config_sync", SimpleNamespace(apply_snapshot=apply_snapshot)
    )

    row = {
        "config_id": "account",
        "config_data": {"id": "account", "oauth_subject": "subject", "access_token": "synthetic"},
    }
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=[row]))
    async with httpx.AsyncClient(transport=transport) as client:
        await lifecycle.startup_sync(SimpleNamespace(auth=RuntimeAuthContext()), client)
    call = apply_snapshot.await_args.kwargs
    config = call["snapshot"].configs[0]
    assert isinstance(config, DeviceConfig)
    assert config.access_token.get_secret_value() == "synthetic"
    assert call["apply_config"] is lifecycle.apply_config
    assert call["remove_config"] is lifecycle.remove_config
