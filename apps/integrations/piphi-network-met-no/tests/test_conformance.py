from __future__ import annotations

import httpx
import pytest

from piphi_network_met_no.main import app


@pytest.mark.anyio
async def test_runtime_auth_fails_closed_except_health(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "expected")
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "testkit-container")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        for path in ("/entities", "/state", "/diagnostics", "/ui-config", "/openapi.json", "/docs"):
            assert (await client.get(path)).status_code == 401
        headers = {"X-PiPhi-Integration-Token": "expected", "X-Container-Id": "testkit-container"}
        assert (await client.get("/entities", headers=headers)).status_code == 200


@pytest.mark.anyio
async def test_missing_runtime_auth_configuration_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/entities")).status_code == 503
