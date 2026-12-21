from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from piphi_runtime_kit_python import RuntimeAuthContext

from piphi_network_sonoff_lan import lifecycle
from piphi_network_sonoff_lan.app import create_app
from piphi_network_sonoff_lan.schemas import DeviceConfig


def _path(value: str) -> str:
    return value.replace("{config_id}", "example").replace("{device_id}", "example")


def test_only_health_is_public_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    app = create_app()
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    for route in app.routes:
        if not isinstance(route, APIRoute) or route.path == "/health":
            continue
        method = next(iter(route.methods - {"HEAD", "OPTIONS"}))
        assert client.request(method, _path(route.path)).status_code == 503
    assert client.get("/openapi.json").status_code == 503


def test_runtime_token_guards_operational_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "sonoff-token")
    client = TestClient(create_app(), headers={"X-Container-Id": "owned"})
    assert client.get("/contract").status_code == 401
    assert (
        client.get("/contract", headers={"X-PiPhi-Integration-Token": "wrong"}).status_code == 401
    )
    assert (
        client.get("/contract", headers={"X-PiPhi-Integration-Token": "sonoff-token"}).status_code
        == 200
    )


@pytest.mark.anyio
async def test_startup_rehydrates_core_configs(monkeypatch: pytest.MonkeyPatch) -> None:
    apply_snapshot = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(lifecycle, "config_sync", SimpleNamespace(apply_snapshot=apply_snapshot))
    row = {
        "config_id": "switch",
        "config_data": {"id": "switch", "host": "switch.local", "diy_device_id": "100000140e"},
    }
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=[row]))
    async with httpx.AsyncClient(transport=transport) as client:
        await lifecycle.startup_sync(SimpleNamespace(auth=RuntimeAuthContext()), client)
    call = apply_snapshot.await_args.kwargs
    config = call["snapshot"].configs[0]
    assert isinstance(config, DeviceConfig)
    assert config.host == "switch.local:8081"
    assert call["apply_config"] is lifecycle.apply_config
