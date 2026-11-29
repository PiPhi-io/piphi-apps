from __future__ import annotations

import httpx
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from piphi_network_nut.main import app
from piphi_network_nut.runtime_auth import authorize_runtime_request

HEADERS = {"x-container-id": "nut-container", "x-piphi-integration-token": "nut-token"}


@pytest.mark.anyio
async def test_runtime_auth_and_fail_closed_command_route() -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/diagnostics")).status_code == 401
        assert (await client.get("/ui-config", headers=HEADERS)).status_code == 200
        denied = await client.post("/command", headers=HEADERS, json={"command": "INSTCMD", "params": {"name": "load.off"}})
        assert denied.status_code == 405
        assert "read-only" in denied.json()["detail"]
        assert (await client.post("/telemetry/example", headers=HEADERS)).status_code == 404
        assert (await client.post("/events/example", headers=HEADERS)).status_code == 404


@pytest.mark.anyio
@pytest.mark.parametrize(
    "payload",
    [
        {"command": "SET", "params": {"variable": "battery.charge", "value": "0"}},
        {"command": "INSTCMD", "params": {"name": "load.off"}},
        {"command": "FSD"},
        {"command": "LOGIN", "params": {"ups": "ups1"}},
        {"command": "shutdown.return"},
        {"command": "outlet.1.load.off"},
        {"command": "arbitrary", "params": {"raw": "VER"}},
    ],
)
async def test_every_mutating_command_shape_is_rejected(payload) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.post("/command", headers=HEADERS, json=payload)
    assert denied.status_code == 405
    assert denied.json() == {"detail": "This integration is strictly read-only; commands are not supported"}


class AuthState:
    def __init__(self, container: str = "", token: str = "") -> None:
        self.container, self.token = container, token
    def resolve(self): return self.container, self.token
    def update(self, *, container_id: str, internal_token: str): self.container, self.token = container_id, internal_token


def request(headers: list[tuple[bytes, bytes]]) -> Request:
    return Request({"type": "http", "method": "GET", "path": "/state", "headers": headers})


def test_runtime_auth_bootstrap_complete_wrong_and_incomplete_matrix() -> None:
    from types import SimpleNamespace
    auth = AuthState()
    runtime = SimpleNamespace(auth=auth)
    complete = request([(b"x-container-id", b"container"), (b"x-piphi-integration-token", b"token")])
    authorize_runtime_request(complete, runtime_context=runtime, allow_bootstrap=True)
    assert auth.resolve() == ("container", "token")
    authorize_runtime_request(complete, runtime_context=runtime)
    with pytest.raises(HTTPException) as wrong:
        authorize_runtime_request(request([(b"x-container-id", b"container"), (b"x-piphi-integration-token", b"wrong")]), runtime_context=runtime)
    assert wrong.value.status_code == 401
    with pytest.raises(HTTPException) as missing:
        authorize_runtime_request(request([(b"x-container-id", b"container")]), runtime_context=runtime)
    assert missing.value.status_code == 401


def test_runtime_auth_fails_closed_when_runtime_identity_is_partial_or_unconfigured() -> None:
    from types import SimpleNamespace
    complete = request([(b"x-container-id", b"container"), (b"x-piphi-integration-token", b"token")])
    with pytest.raises(HTTPException) as partial:
        authorize_runtime_request(complete, runtime_context=SimpleNamespace(auth=AuthState("container", "")))
    assert partial.value.status_code == 503
    with pytest.raises(HTTPException) as absent:
        authorize_runtime_request(complete, runtime_context=SimpleNamespace(auth=AuthState()))
    assert absent.value.status_code == 503
