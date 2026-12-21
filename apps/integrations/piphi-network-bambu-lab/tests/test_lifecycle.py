from __future__ import annotations

import asyncio
import json
import socket
from email.parser import BytesParser

import httpx
import pytest
from fastapi import HTTPException

from piphi_network_bambu_lab import lifecycle, state
from piphi_network_bambu_lab.main import app
from piphi_network_bambu_lab.schemas import DeviceConfig

INTEGRATION = "fc646000-ad99-41c2-a010-971110bbfbb1"


def printer(code):
    return {
        "id": "printer",
        "host": "192.168.1.50",
        "serial": "ABC123456",
        "model": "P1S",
        "access_code": code,
        "developer_mode_acknowledged": True,
    }


def core_row(key="printer", serial="ABC123456"):
    return {
        "container_id": "bambu",
        "integration_id": INTEGRATION,
        "active": True,
        "config_id": key,
        "config_data": dict(printer("fresh-code"), id=key, config_id=key, serial=serial),
    }


@pytest.fixture
def managed_runtime(tmp_path, monkeypatch):
    path = tmp_path / "configs.json"
    path.write_text(json.dumps({"container_id": "bambu", "configs": [printer("stale-code")]}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "bambu")
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INTEGRATION)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(state.runtime.auth, "container_id", "")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        monkeypatch.setenv("PIPHI_CORE_BASE_URL", f"http://127.0.0.1:{sock.getsockname()[1]}")
        yield sock


@pytest.mark.parametrize("result", ["denied", "empty", "fresh", "outer-only", "invalid"])
async def test_only_authenticated_core_rows_can_start_mqtt(managed_runtime, mock_mqtt, result):
    requests = []

    async def core(reader, writer):
        request = await reader.readline()
        headers = BytesParser().parsebytes(await reader.readuntil(b"\r\n\r\n"))
        requests.append(
            (
                request.split()[1],
                headers.get("X-Container-Id"),
                headers.get("X-PiPhi-Integration-Token"),
            )
        )
        if result == "denied":
            writer.write(b"HTTP/1.1 409 Conflict\r\n")
            body = {"detail": {"reason_code": "helper_continuity_unverified"}}
        else:
            writer.write(b"HTTP/1.1 200 OK\r\n")
            body = [] if result == "empty" else [core_row()]
            if result == "outer-only":
                del body[0]["config_data"]["id"]
                del body[0]["config_data"]["config_id"]
            if result == "invalid":
                body = [{"config_data": {"id": "invalid"}}]
        writer.write(b"Content-Type: application/json\r\nConnection: close\r\n\r\n")
        writer.write(json.dumps(body).encode())
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_server(core, sock=managed_runtime), lifecycle.lifespan(app):
        assert requests == [
            (
                b"/api/v2/integrations/config/fetch/all/by/container/internal?container_id=bambu",
                "bambu",
                "test-token",
            )
        ]
        codes = [session.kwargs["access_code"] for session in mock_mqtt.instances]
        accepted = result in {"fresh", "outer-only"}
        assert codes == (["fresh-code"] if accepted else [])
        assert state.registry.ids() == (["printer"] if accepted else [])
        if accepted:
            assert mock_mqtt.instances[0].connected
            config = state.runtime_data.configs["printer"]
            assert config.id == config.config_id == "printer"
            assert (config.container_id, config.integration_id) == ("bambu", INTEGRATION)
        else:
            assert not state.runtime_data.configs
    assert not state._sessions
    assert all(session.stopped for session in mock_mqtt.instances)


async def pull(rows):
    async def respond(request):
        return httpx.Response(200, json=rows)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        await lifecycle.startup_sync(state.runtime, client)


@pytest.fixture
def authenticated(managed_runtime, monkeypatch):
    monkeypatch.setattr(state.runtime.auth, "container_id", "bambu")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "test-token")


@pytest.mark.parametrize(
    "level,key,value",
    [
        ("outer", "container_id", "foreign"),
        ("outer", "integration_id", "piphi-network-bambu-lab"),
        ("outer", "integration_id", None),
        ("outer", "config_id", "wrong"),
        ("outer", "active", False),
        ("outer", "active", 1),
        ("outer", "containerId", "foreign"),
        ("outer", "config_data", []),
        ("outer", "simulation_mode", True),
        ("inner", "simulation_mode", "false"),
        ("inner", "simulationMode", True),
        ("inner", "settings", {"simulation_mode": 0}),
        ("inner", "container_id", "foreign"),
        ("inner", "container_id", ""),
        ("inner", "containerId", "foreign"),
        ("inner", "integration_id", INTEGRATION.upper()),
        ("inner", "integrationId", "foreign"),
        ("inner", "integration_id", None),
        ("inner", "id", "wrong"),
        ("inner", "config_id", "wrong"),
        ("inner", "configId", "wrong"),
        ("inner", "access_code", "********"),
        ("inner", "access_code", "••••••••"),
    ],
)
async def test_mixed_pull_cannot_replace_live_credentials(
    authenticated, mock_mqtt, level, key, value
):
    await state.apply_config(DeviceConfig.model_validate(printer("original-code")))
    original = state._sessions["printer"]
    second = core_row("second", "DEF123456")
    target = second if level == "outer" else second["config_data"]
    target[key] = value
    await pull([core_row(), second])
    assert mock_mqtt.instances == [original]
    assert original.connected
    assert state.runtime_data.configs["printer"].access_code.get_secret_value() == "original-code"


@pytest.mark.parametrize("missing", ["container_id", "integration_id", "config_id", "active"])
async def test_nested_claims_cannot_substitute_for_missing_row_scope(
    authenticated, mock_mqtt, missing
):
    row = core_row()
    row["config_data"].update(container_id="bambu", integration_id=INTEGRATION)
    del row[missing]
    await pull([row])
    assert not mock_mqtt.instances


@pytest.mark.parametrize("bad", [None, {}, core_row(), core_row("second"), {"config_data": None}])
async def test_malformed_or_duplicate_rows_reject_entire_pull(authenticated, mock_mqtt, bad):
    await pull([core_row(), bad])
    assert not mock_mqtt.instances


@pytest.mark.parametrize("missing", [("id",), ("config_id",), ("id", "config_id")])
async def test_outer_record_id_supplies_omitted_nested_ids(authenticated, mock_mqtt, missing):
    row = core_row()
    for name in missing:
        del row["config_data"][name]
    await pull([row])
    config = state.runtime_data.configs["printer"]
    assert config.id == config.config_id == "printer"
    assert [session.kwargs["access_code"] for session in mock_mqtt.instances] == ["fresh-code"]


@pytest.mark.parametrize("name", ["id", "config_id", "configId"])
@pytest.mark.parametrize("value", ["other", None, "", 42])
async def test_supplied_nested_id_cannot_be_overwritten_by_outer_id(
    authenticated, mock_mqtt, name, value
):
    row = core_row("second", "DEF123456")
    data = row["config_data"]
    del data["id"], data["config_id"]
    data[name] = value
    await pull([core_row(), row])
    assert not mock_mqtt.instances
    assert not state.runtime_data.configs


@pytest.mark.parametrize("field", ["container_id", "internal_token"])
async def test_wrong_runtime_auth_cannot_fetch_replacements(
    authenticated, monkeypatch, mock_mqtt, field
):
    monkeypatch.setattr(state.runtime.auth, field, "other")
    await pull([core_row()])
    assert not mock_mqtt.instances


async def test_complete_matching_scope_accepts_multiple_printers(authenticated, mock_mqtt):
    second = core_row("second", "DEF123456")
    second["config_data"].update(container_id="bambu", integration_id=INTEGRATION)
    await pull([core_row(), second])
    assert sorted(state.registry.ids()) == ["printer", "second"]
    assert all(session.connected for session in mock_mqtt.instances)


@pytest.mark.parametrize(
    "name", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"]
)
async def test_cached_auth_cannot_substitute_for_managed_environment(
    authenticated, monkeypatch, mock_mqtt, name
):
    monkeypatch.delenv(name)
    await pull([core_row()])
    assert not mock_mqtt.instances


@pytest.mark.parametrize("stage", ["ready", "registration", "config"])
@pytest.mark.parametrize("stop_raises", [False, True])
async def test_cancelled_replacement_stops_only_candidate_and_preserves_cancellation(
    monkeypatch, mock_mqtt, stage, stop_raises
):
    await state.apply_config(DeviceConfig.model_validate(printer("original-code")))
    original = state._sessions["printer"]
    waiting = asyncio.Event()
    lock = asyncio.Lock()
    if stage == "registration":
        monkeypatch.setattr(state.runtime_data, "config_lock", lock)
    elif stage == "config":
        monkeypatch.setitem(state.runtime_data.locks, "printer", lock)

    async def ready(self):
        waiting.set()
        if stage == "ready":
            await asyncio.Future()

    def stop(self):
        self.connected = False
        self.stopped = True
        if stop_raises and self is not original:
            raise OSError("cleanup error")

    monkeypatch.setattr(mock_mqtt, "wait_ready", ready)
    monkeypatch.setattr(mock_mqtt, "stop", stop)
    async with lock:
        replacement = DeviceConfig.model_validate(printer("new-code"))
        task = asyncio.create_task(state.apply_config(replacement))
        await asyncio.wait_for(waiting.wait(), timeout=2)
        task.cancel("shutdown")
        with pytest.raises(asyncio.CancelledError, match="shutdown"):
            await task
    assert mock_mqtt.instances[-1].stopped
    assert state._sessions == {"printer": original}
    assert original.connected


@pytest.mark.parametrize("missing_auth", [False, True])
async def test_no_offline_credentials_when_core_unreachable_or_auth_missing(
    managed_runtime, monkeypatch, mock_mqtt, missing_auth
):
    # The loopback port is reserved but not listening.
    if missing_auth:
        monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
    async with lifecycle.lifespan(app):
        assert not mock_mqtt.instances
        assert not state.registry.ids()
        assert not state.runtime_data.configs


async def test_partial_startup_failure_stops_started_printers(monkeypatch, mock_mqtt):
    async def partial_startup(runtime_context, client):
        await state.apply_config(lifecycle.DeviceConfig.model_validate(printer("fresh-code")))
        raise ConnectionError("second printer failed")

    monkeypatch.setattr(lifecycle, "startup_sync", partial_startup)
    with pytest.raises(ConnectionError, match="second printer failed"):
        async with lifecycle.lifespan(app):
            pytest.fail("startup should have failed")
    assert mock_mqtt.instances[0].stopped
    assert not state._sessions
    assert not state.runtime_data.configs
    assert not state.registry.entries and not state.registry.state_snapshots
    assert not state.registry.recent_events


@pytest.mark.parametrize("partial", [False, True])
async def test_owner_exit_forgets_credentials_generation_and_pending_work(monkeypatch, mock_mqtt, partial):
    started = asyncio.Event()
    config = DeviceConfig.model_validate(printer("fixture-code"))
    pending = []

    async def blocked():
        started.set()
        await asyncio.Event().wait()

    async def startup(runtime, client):
        await state.apply_config(config)
        runtime.set_current_generation(42)
        task = asyncio.create_task(blocked())
        pending.append(task)
        runtime.process_state.background_tasks.add(task)
        await started.wait()
        if partial:
            raise ConnectionError("partial")

    monkeypatch.setattr(lifecycle, "startup_sync", startup)
    try:
        async with asyncio.timeout(2):
            try:
                async with lifecycle.lifespan(app):
                    assert not partial
            except ConnectionError:
                assert partial
            mock_mqtt.instances[0].kwargs["on_failure"]("invalid_auth")
            await asyncio.sleep(0)
            assert pending[0].cancelled()
            assert not state.runtime.process_state.background_tasks
            assert not state.runtime_data.configs and not state.runtime_data.failures
            assert not state.runtime_data.locks and not state._reports
            assert not state.registry.entries and not state.registry.state_snapshots
            assert not state.registry.recent_events
            assert state.config_sync.get_current_generation() is None
            assert not state.runtime.auth.container_id and not state.runtime.auth.internal_token
            monkeypatch.setenv("PIPHI_CONTAINER_ID", "new-owner")
            with pytest.raises(HTTPException) as rejected:
                await state.apply_config(DeviceConfig.model_validate(printer("********")))
            assert rejected.value.status_code == 422
            assert len(mock_mqtt.instances) == 1
    finally:
        for task in pending:
            task.cancel()
            state.runtime.process_state.background_tasks.discard(task)
        await asyncio.gather(*pending, return_exceptions=True)
        state.runtime.set_current_generation(None)


async def test_owner_shutdown_cancels_unregistered_session(monkeypatch, mock_mqtt):
    started = asyncio.Event()

    async def wait_ready(session):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(mock_mqtt, "wait_ready", wait_ready)
    async with asyncio.timeout(2):
        candidate = asyncio.create_task(state.apply_config(DeviceConfig.model_validate(printer("fixture-code"))))
        try:
            await started.wait()
            await state.close_sessions()
            assert candidate.cancelled()
            assert mock_mqtt.instances[0].stopped
            assert not state.registry.entries
        finally:
            candidate.cancel()
            await asyncio.gather(candidate, return_exceptions=True)
