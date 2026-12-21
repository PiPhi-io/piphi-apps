import asyncio
from datetime import UTC, datetime
from importlib import import_module
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from piphi_runtime_kit_python import AutomationActionResult, AutomationRegistry, SQLiteAutomationIdempotencyStore

from piphi_network_thinqconnect.app import app
from piphi_network_thinqconnect.contract.config import routes
from piphi_network_thinqconnect.lib.client import ThinQClientError
from piphi_network_thinqconnect.lib.store import credential_store, registry

NOW = 1_700_000_030
CONFIG = {
    "id": "sample", "device_id": "sim-thinq-ac", "device_type": "DEVICE_AIR_CONDITIONER",
    "country_code": "US", "access_token": "peer-token",
}
REFRESH = {"command": "refresh", "device_id": CONFIG["device_id"]}
commands = import_module("piphi_network_thinqconnect.contract.command.router")


def open_ledger(monkeypatch, tmp_path):
    store = SQLiteAutomationIdempotencyStore(tmp_path / "actions.sqlite")
    actions = AutomationRegistry(idempotency_store=store)
    actions.action("refresh")(commands._execute_registered_command)
    monkeypatch.setattr(commands, "automation_registry", actions)
    return store


@pytest.fixture
def lab(monkeypatch, provider_peer):
    monkeypatch.setattr(routes, "wall_time", lambda: datetime.fromtimestamp(NOW, UTC))
    monkeypatch.setattr(routes, "start_device_poll_task", lambda **kw: None)
    fetch = AsyncMock(side_effect=provider_peer.fetch_device_snapshot)
    monkeypatch.setattr(provider_peer, "fetch_device_snapshot", fetch)
    status = provider_peer._snapshots[CONFIG["device_id"]]["status"]
    status["timestamp"] = NOW - 10
    headers = {"X-Container-Id": "runtime-456", "X-PiPhi-Integration-Token": "secret-token"}
    registry.entries.clear()
    registry.state_snapshots.clear()
    credential_store.clear()
    with TestClient(app, headers=headers) as client:
        assert client.post("/config", json=CONFIG).status_code == 200
        client.headers["X-PiPhi-Idempotency-Key"] = uuid4().hex
        status["timestamp"] = NOW
        fetch.reset_mock()
        yield client, status, fetch
    registry.entries.clear()
    registry.state_snapshots.clear()
    credential_store.clear()


def assert_private_error(response):
    assert response.status_code >= 400
    for value in ("peer-token", "secret-token", "23.5", "current_temperature_c"):
        assert value not in response.text


@pytest.mark.parametrize("replace", [False, True])
def test_key_cannot_cross_device_or_config_generation(lab, replace):
    client, _, fetch = lab
    assert client.post("/command", json=REFRESH).status_code == 200
    config = {**CONFIG, "access_token": "replacement"} if replace else {
        **CONFIG, "id": "cold", "device_id": "sim-thinq-fridge", "device_type": "DEVICE_REFRIGERATOR",
    }
    assert client.post("/config", json=config).status_code == 200
    response = client.post("/command", json={**REFRESH, "device_id": config["device_id"]})
    assert response.status_code == 409
    assert_private_error(response)
    assert fetch.await_count == 2


def test_retry_rechecks_auth_and_source_age_without_another_read(lab, monkeypatch):
    client, _, fetch = lab
    first = client.post("/command", json=REFRESH).json()
    assert first["status"] == "ok" and first["replayed"] is False
    denied = client.post("/command", json=REFRESH, headers={"X-PiPhi-Integration-Token": "invalid"})
    assert denied.status_code == 401
    assert client.post("/command", json=REFRESH).json() == {**first, "replayed": True}
    monkeypatch.setattr(routes, "wall_time", lambda: datetime.fromtimestamp(NOW + 301, UTC))
    assert_private_error(client.post("/command", json=REFRESH))
    assert fetch.await_count == 1


@pytest.mark.parametrize("fields", [
    {}, {"timestamp": NOW - 301}, {"timestamp": NOW, "cached": True}, {"timestamp": NOW - 10},
])
def test_unconfirmed_read_is_not_a_success(lab, fields):
    client, status, _ = lab
    status.pop("timestamp")
    status.update(fields)
    assert_private_error(client.post("/command", json=REFRESH))


def test_unexpected_provider_error_is_private(lab):
    client, _, fetch = lab
    fetch.side_effect = RuntimeError("peer-token current_temperature_c=23.5")
    assert_private_error(client.post("/command", json=REFRESH))


def test_repeated_writes_stay_rejected(lab, provider_peer, monkeypatch):
    client, _, fetch = lab
    write = AsyncMock()
    monkeypatch.setattr(provider_peer, "execute_device_command", write)
    payload = {**REFRESH, "command": "set_target_temperature", "args": {"temperature": 25}}
    for _ in range(2):
        response = client.post("/command", json=payload)
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "live_write_unverified"
    write.assert_not_awaited()
    fetch.assert_not_awaited()


def test_terminal_failure_only_replays_for_original_device(lab):
    client, _, fetch = lab
    assert client.post("/config", json={
        **CONFIG, "id": "cold", "device_id": "sim-thinq-fridge", "device_type": "DEVICE_REFRIGERATOR",
    }).status_code == 200
    fetch.reset_mock()
    fetch.side_effect = ThinQClientError("peer-token", category="invalid_pat")
    for _ in range(2):
        response = client.post("/command", json=REFRESH)
        assert response.status_code == 401
        assert_private_error(response)
    other = client.post("/command", json={**REFRESH, "device_id": "sim-thinq-fridge"})
    assert other.status_code == 409
    assert_private_error(other)
    assert fetch.await_count == 1


def test_legacy_unbound_failure_is_not_authoritative(lab, tmp_path, monkeypatch):
    client, _, fetch = lab
    store = open_ledger(monkeypatch, tmp_path)
    key = client.headers["X-PiPhi-Idempotency-Key"]
    failure = AutomationActionResult.failure("peer-token", metadata={"status_code": 403})
    client.portal.call(store.put, f"refresh:{key}", failure)
    response = client.post("/command", json=REFRESH)
    assert response.status_code == 409
    assert_private_error(response)
    fetch.assert_not_awaited()


def test_ambiguous_physical_id_requires_explicit_config(lab):
    client, _, fetch = lab
    second = {**CONFIG, "id": "second", "access_token": "different-account"}
    assert client.post("/config", json=second).status_code == 200
    fetch.reset_mock()
    assert client.post("/command", json=REFRESH).status_code == 409
    fetch.assert_not_awaited()
    assert client.post("/command", json={**REFRESH, "device_id": "sample"}).status_code == 200
    assert fetch.await_count == 1


def test_reopened_sqlite_ledger_rejects_regenerated_config(lab, tmp_path, monkeypatch):
    client, _, fetch = lab
    open_ledger(monkeypatch, tmp_path)
    assert client.post("/command", json=REFRESH).status_code == 200
    open_ledger(monkeypatch, tmp_path)
    assert client.post("/command", json=REFRESH).json()["replayed"] is True
    assert client.post("/config", json=CONFIG).status_code == 200
    response = client.post("/command", json=REFRESH)
    assert response.status_code == 409
    assert_private_error(response)
    assert fetch.await_count == 2


@pytest.mark.parametrize("replace", [False, True])
def test_concurrent_key_waiters_recheck_generation(lab, monkeypatch, replace):
    client, _, fetch = lab
    dispatch = commands.dispatch_automation_action_from_fastapi
    provider = fetch.side_effect

    async def exercise():
        entered, waiting, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def blocked(**kwargs):
            entered.set()
            await release.wait()
            if replace:
                raise ThinQClientError("peer-token", category="invalid_pat")
            return await provider(**kwargs)

        async def track_dispatch(*args):
            if entered.is_set():
                waiting.set()
            return await dispatch(*args)

        fetch.side_effect = blocked
        monkeypatch.setattr(commands, "dispatch_automation_action_from_fastapi", track_dispatch)
        async with asyncio.timeout(5), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", headers=client.headers,
        ) as peer:
            first = asyncio.create_task(peer.post("/command", json=REFRESH))
            await entered.wait()
            second = asyncio.create_task(peer.post("/command", json=REFRESH))
            await waiting.wait()
            if replace:
                fetch.side_effect = provider
                assert (await peer.post("/config", json=CONFIG)).status_code == 200
            release.set()
            return await asyncio.gather(first, second)

    responses = client.portal.call(exercise)
    if replace:
        assert [response.status_code for response in responses] == [409, 409]
        assert fetch.await_count == 2
    else:
        assert [response.json()["replayed"] for response in responses] == [False, True]
        assert fetch.await_count == 1


@pytest.mark.parametrize("fields", [{"device_id": "peer-token"}, {"args": {"peer-token": 23.5}}])
def test_write_errors_do_not_echo_untrusted_identifiers(lab, fields):
    client, _, _ = lab
    payload = {**REFRESH, "command": "set_target_temperature", **fields}
    assert_private_error(client.post("/command", json=payload))
