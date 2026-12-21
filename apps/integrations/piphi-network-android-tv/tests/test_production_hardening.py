from __future__ import annotations

from unittest.mock import AsyncMock

import httpx
import pytest

from piphi_network_android_tv import lifecycle
from piphi_network_android_tv.app import create_app
from piphi_network_android_tv.network_policy import is_allowed_local_address
from piphi_network_android_tv.routes import config
from piphi_network_android_tv.schemas import DeviceConfig
from piphi_network_android_tv.security import REDACTED, redact


@pytest.mark.anyio
async def test_only_health_is_public_and_wrong_auth_fails_closed() -> None:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/diagnostics")).status_code == 401
        response = await client.get(
            "/diagnostics",
            headers={"X-Container-Id": "test-container", "X-PiPhi-Integration-Token": "wrong"},
        )
        assert response.status_code == 401


def test_recursive_redaction_and_local_address_policy() -> None:
    value = {"nested": [{"token": "top-secret", "safe": "ok"}], "pin": "123456"}
    assert redact(value) == {
        "nested": [{"token": REDACTED, "safe": "ok"}],
        "pin": REDACTED,
    }
    assert is_allowed_local_address("192.168.10.4") is True
    assert is_allowed_local_address("169.254.2.3") is True
    assert is_allowed_local_address("127.0.0.1") is False
    assert is_allowed_local_address("8.8.8.8") is False


@pytest.mark.anyio
async def test_startup_rehydrates_core_managed_configs(monkeypatch: pytest.MonkeyPatch) -> None:
    apply_snapshot = AsyncMock()
    monkeypatch.setattr(type(config.config_sync), "apply_snapshot", apply_snapshot)
    rows = [{"config_id": "test", "config_data": {"id": "test", "host": "tv.local"}}]
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=rows))
    async with httpx.AsyncClient(transport=transport) as client:
        await lifecycle.startup_sync(lifecycle.runtime, client)
    apply_snapshot.assert_awaited_once()
    snapshot = apply_snapshot.await_args.kwargs["snapshot"]
    assert snapshot.container_id == "test-container" and snapshot.generation is None
    assert isinstance(snapshot.configs[0], DeviceConfig)
