from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock
from xml.etree.ElementTree import ParseError

import httpx
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import SecretStr

from piphi_network_plex import lifecycle
from piphi_network_plex.app import create_app
from piphi_network_plex.plex_client import PlexClient, PlexServer
from piphi_network_plex.schemas import DeviceConfig
from piphi_network_plex.state import apply_config, plex_service, registry


class SequencedClient:
    def __init__(self, outcomes):
        self.outcomes = iter(outcomes)
        self.active = 0
        self.maximum = 0

    async def discover(self, token: str, **_kwargs):
        self.active += 1
        self.maximum = max(self.maximum, self.active)
        await asyncio.sleep(0)
        self.active -= 1
        outcome = next(self.outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return [PlexServer("server-1", "Home", "http://plex:32400", token)]

    async def request(self, _server, path: str, **_kwargs):
        if path == "/status/sessions":
            return {
                "MediaContainer": {
                    "Metadata": [
                        {
                            "sessionKey": "private-session",
                            "title": "Private title",
                            "User": {"title": "Private user"},
                            "Player": {"title": "Bedroom", "state": "playing"},
                        }
                    ]
                }
            }
        return {"MediaContainer": {"Metadata": []}}

    @staticmethod
    def metadata(payload):
        return payload.get("MediaContainer", {}).get("Metadata", [])


def _path(value: str) -> str:
    return value.replace("{config_id}", "example").replace("{instance_id}", "example")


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


def test_runtime_token_guards_provider_and_widget_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "plex-token")
    client = TestClient(create_app())
    assert client.get("/provider/instances").status_code == 401
    assert client.get("/widgets/plex-server-overview/dist/widget.js").status_code == 401
    headers = {"X-PiPhi-Integration-Token": "plex-token", "X-Container-Id": "plex-container"}
    assert client.get("/provider/instances", headers=headers).status_code == 200
    assert (
        client.get("/widgets/plex-server-overview/dist/widget.js", headers=headers).status_code
        == 200
    )


@pytest.mark.anyio
@pytest.mark.parametrize("error", [ValueError, ParseError])
async def test_malformed_initial_discovery_returns_safe_502(monkeypatch, error, caplog, runtime_headers) -> None:
    failure = error("upstream echoed replacement-secret")
    monkeypatch.setattr(plex_service, "client", SequencedClient([failure, True, failure]))
    monkeypatch.setattr("piphi_network_plex.service.schedule_telemetry_delivery", lambda **kw: None)
    payload = {"id": "manual", "config_id": "manual", "token": "replacement-secret"}
    transport = httpx.ASGITransport(app=create_app(), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=runtime_headers) as client:
        rejected = await client.post("/config", json=payload)
        assert rejected.status_code == 502
        assert "manual" not in plex_service.connections
        assert registry.get("manual") is None

        await apply_config(DeviceConfig(id="manual", config_id="manual", token="original-secret"))
        original = plex_service.connections["manual"]
        snapshot = registry.state_snapshots["manual"]
        replacement = await client.post("/config", json=payload)
        assert replacement.status_code == 502
        assert plex_service.connections["manual"] is original
        assert original.task and not original.task.done()
        assert registry.state_snapshots["manual"] == snapshot
        assert "replacement-secret" not in rejected.text + replacement.text + caplog.text


@pytest.mark.anyio
async def test_transactional_reconfiguration_serialization_and_privacy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = plex_service.client
    fake = SequencedClient(
        [
            True,
            httpx.ConnectError("private upstream failure"),
            httpx.ConnectError("provider down"),
            True,
            True,
            True,
        ]
    )
    plex_service.client = fake
    emitted: list[str] = []
    monkeypatch.setattr(
        "piphi_network_plex.service.schedule_telemetry_delivery", lambda **_kwargs: None
    )
    monkeypatch.setattr(
        "piphi_network_plex.service.schedule_event_delivery",
        lambda **kwargs: emitted.append(kwargs["event_type"]),
    )
    config = DeviceConfig(id="private", config_id="private", token="first-secret")
    try:
        await apply_config(config)
        assert isinstance(config.token, SecretStr)
        assert "first-secret" not in repr(config)
        state = registry.state_snapshots["private"]["state"]
        assert state["active_sessions"] == 1
        assert "sessions" not in state

        replacement = config.model_copy(update={"token": SecretStr("replacement-secret")})
        with pytest.raises(httpx.ConnectError):
            await apply_config(replacement)
        retained = plex_service.connections["private"]
        assert retained.config.token.get_secret_value() == "first-secret"

        failed = await plex_service.refresh("private")
        assert failed["available"] is False and failed["stale"] is True
        recovered = await plex_service.refresh("private")
        assert recovered["available"] is True
        assert emitted.count("plex.server.unavailable") == 1
        assert emitted.count("plex.server.recovered") == 1

        results = await asyncio.gather(
            plex_service.refresh("private"), plex_service.refresh("private")
        )
        assert all(result["available"] for result in results)
        assert fake.maximum == 1
    finally:
        plex_service.client = original


@pytest.mark.parametrize(
    "selection",
    [
        {"simulation_mode": True},
        {"simulation_mode": "true"},
        {"base_url": " Simulator://plex "},
        {"host": "simulator://plex"},
    ],
)
def test_reject_simulation_before_discovery(selection) -> None:
    with pytest.raises(ValueError, match="simulat"):
        DeviceConfig(id="invalid", token="test-token", **selection)


def test_setup_requires_token_without_simulator() -> None:
    from piphi_network_plex.contract import CONFIG_SCHEMA

    assert "simulation_mode" not in CONFIG_SCHEMA["schema"]["properties"]
    assert "simulation_mode" not in CONFIG_SCHEMA["uiSchema"]
    assert "token" in CONFIG_SCHEMA["schema"]["required"]
    with pytest.raises(ValueError, match="token"):
        DeviceConfig(id="invalid")


@pytest.mark.asyncio
async def test_reject_simulation_in_unvalidated_copy_before_io(monkeypatch) -> None:
    fake = SequencedClient([True])
    monkeypatch.setattr(plex_service, "client", fake)
    config = DeviceConfig(id="copy", token="test-token")
    with pytest.raises(ValueError, match="simulat"):
        await apply_config(config.model_copy(update={"simulation_mode": True}))
    assert fake.maximum == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        httpx.ReadTimeout("private upstream error"),
        {"ok": True},
        {"MediaContainer": {"size": "1", "Metadata": []}},
        {"MediaContainer": {"size": 0, "Metadata": [{"sessionKey": "2"}]}},
        {"MediaContainer": {"size": "3", "Metadata": [{}, {}]}},
    ],
)
async def test_failed_session_reads_keep_last_complete_sample(monkeypatch, failure) -> None:
    fake = SequencedClient([True] * 4)
    monkeypatch.setattr(plex_service, "client", fake)
    events = []
    metrics = []
    monkeypatch.setattr(
        "piphi_network_plex.service.schedule_event_delivery",
        lambda **kw: events.append(kw["event_type"]),
    )
    monkeypatch.setattr(
        "piphi_network_plex.service.schedule_telemetry_delivery",
        lambda **kw: metrics.append(kw["metrics"]),
    )
    await apply_config(DeviceConfig(id="sample", config_id="sample", token="test-token"))
    first = registry.state_snapshots["sample"]["state"]
    assert first["active_sessions"] == 1

    async def fail(*args):
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(fake, "request", fail)
    for count in (1, 2):
        state = await plex_service.refresh("sample")
        assert state["stale"] and not state["available"]
        assert state["consecutive_failures"] == count
        assert state["active_sessions"] == 1
        assert state["last_success_at"] == first["last_success_at"]
        assert "private" not in str(state)
    assert events == ["plex.server.unavailable"]
    assert all(row.get("active_sessions") != 0 for row in metrics)

    async def empty(*args):
        return {"MediaContainer": {"size": 0}}

    monkeypatch.setattr(fake, "request", empty)
    recovered = await plex_service.refresh("sample")
    assert not recovered["stale"] and recovered["active_sessions"] == 0
    assert events[-2:] == ["plex.server.recovered", "plex.sessions.changed"]


@pytest.mark.asyncio
async def test_discovery_does_not_invent_servers(runtime_headers) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://test", headers=runtime_headers
    ) as client:
        response = await client.post("/discover", json={"inputs": {"host": "example.invalid"}})
        assert response.status_code == 200
        assert response.json()["devices"] == []
        assert (await client.get("/entities")).json()["entities"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [False, True], ids=["account-xml", "manual-container"])
async def test_discovery_malformed_response_does_not_stop_poll(monkeypatch, manual) -> None:
    resources = (
        '<MediaContainer><Device provides="server" clientIdentifier="home" owned="1">'
        '<Connection uri="https://home.invalid"/></Device></MediaContainer>'
    )
    replies = iter([resources, "<broken", resources])
    manual_roots = iter([{"machineIdentifier": "home"}, None, {"machineIdentifier": "home"}])

    def handler(request):
        if request.url.path == "/":
            return httpx.Response(200, json={"MediaContainer": next(manual_roots)})
        if request.url.host == "plex.tv":
            return httpx.Response(200, text=next(replies))
        assert request.url.path == "/status/sessions"
        return httpx.Response(200, json={"MediaContainer": {"size": "1", "Metadata": [{}]}})

    monkeypatch.setattr(plex_service, "client", PlexClient(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr("piphi_network_plex.service.schedule_telemetry_delivery", lambda **kw: None)
    monkeypatch.setattr("piphi_network_plex.service.schedule_event_delivery", lambda **kw: None)
    config = DeviceConfig(
        id="poll", config_id="poll", token="test-token", host="home.invalid" if manual else ""
    )
    await apply_config(config)
    connection = plex_service.connections["poll"]
    first = registry.state_snapshots["poll"]["state"]
    # Advance exactly two cycles without waiting for the production interval.
    connection.config = config.model_copy(update={"poll_interval_seconds": 0})
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    failed = registry.state_snapshots["poll"]["state"]
    assert failed["stale"] and failed["active_sessions"] == 1
    assert failed["last_success_at"] == first["last_success_at"]
    await asyncio.sleep(0)
    assert registry.state_snapshots["poll"]["state"]["available"]
    assert connection.task and not connection.task.done()
    await plex_service.close()


@pytest.mark.asyncio
async def test_initial_partial_read_is_stale_without_counts(monkeypatch) -> None:
    fake = SequencedClient([])

    async def discover(token, **kwargs):
        return [PlexServer(name, name, "http://plex.invalid", token) for name in ("a", "b")]

    async def request(server, path):
        if server.machine_id == "b":
            raise httpx.ConnectError("offline")
        return {"MediaContainer": {"Metadata": [{"sessionKey": "1"}]}}

    monkeypatch.setattr(fake, "discover", discover)
    monkeypatch.setattr(fake, "request", request)
    monkeypatch.setattr(plex_service, "client", fake)
    monkeypatch.setattr("piphi_network_plex.service.schedule_telemetry_delivery", lambda **kw: None)
    await apply_config(DeviceConfig(id="partial", config_id="partial", token="test-token"))
    state = registry.state_snapshots["partial"]["state"]
    assert state["stale"] and not state["available"]
    assert state.get("last_success_at") is None
    assert state.get("active_sessions") is None
    assert state.get("transcode_sessions") is None


@pytest.mark.anyio
async def test_mutations_require_explicit_opt_in(monkeypatch) -> None:
    monkeypatch.setattr(plex_service, "client", SequencedClient([True]))
    config = DeviceConfig(id="readonly", config_id="readonly", token="test-token")
    await apply_config(config)
    with pytest.raises(Exception, match="disabled"):
        await plex_service.action("readonly:server-1", "mark_watched", item_id="movie-1")


@pytest.mark.anyio
async def test_startup_rehydrates_core_configs(monkeypatch, runtime_headers) -> None:
    apply = AsyncMock()
    monkeypatch.setattr(lifecycle, "apply_runtime_config_snapshot", apply)
    client = AsyncMock()
    row = {"config_id": "home", "config_data": {"id": "home", "token": "device-token"}}
    foreign = {"config_id": "other", "config_data": {"id": "other", "containerId": "other", "token": "private"}}
    client.get.return_value = httpx.Response(200, json=[row, foreign])
    await lifecycle.startup_sync(lifecycle.runtime, client)
    apply.assert_not_awaited()
    client.get.return_value = httpx.Response(200, json=[row])
    await lifecycle.startup_sync(lifecycle.runtime, client)
    assert client.get.await_args.kwargs["headers"] == runtime_headers
    assert client.get.await_args.kwargs["follow_redirects"] is False
    snapshot = apply.await_args.args[0]
    assert snapshot.container_id == snapshot.configs[0].container_id == "plex-container"
    assert snapshot.configs[0].token.get_secret_value() == "device-token"
