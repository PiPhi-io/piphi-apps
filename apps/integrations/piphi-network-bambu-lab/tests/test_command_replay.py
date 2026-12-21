from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing

import httpx
import pytest
from piphi_runtime_kit_python import AutomationActionResult, SQLiteAutomationIdempotencyStore

from piphi_network_bambu_lab import state
from piphi_network_bambu_lab.main import app
from piphi_network_bambu_lab.schemas import DeviceConfig

TOKEN = "X-PiPhi-Integration-Token"
KEY = "X-PiPhi-Idempotency-Key"


@pytest.fixture
async def api(tmp_path, monkeypatch, mock_mqtt, runtime_headers):
    store = SQLiteAutomationIdempotencyStore(tmp_path / "actions.sqlite3")
    monkeypatch.setattr(state.automations, "idempotency_store", store)
    for key, serial in [("first-private", "ABC123456"), ("other", "DEF123456")]:
        await state.apply_config(
            DeviceConfig(
                id=key,
                host="192.168.1.50",
                serial=serial,
                model="P1S",
                access_code="test-code",
                developer_mode_acknowledged=True,
            )
        )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers=runtime_headers,
    ) as client:
        yield client


async def refresh(api, key="done", **fields):
    return await api.post("/command", headers={KEY: key}, json={"command": "refresh", **fields})


async def test_owner_shutdown_keeps_persisted_receipt_without_live_registration(api, mock_mqtt):
    first = await refresh(api, config_id="first-private")
    assert first.json()["requested"] is True
    await state.close_sessions()
    assert not state.registry.entries and not state.runtime_data.configs
    replay = await refresh(api, config_id="first-private")
    assert replay.json() == {**first.json(), "replayed": True}
    assert [s.requests for s in mock_mqtt.instances] == [1, 0]


@pytest.mark.parametrize("packet,code,category", [
    ("CONNACK", 135, "invalid_auth"), ("DISCONNECT", 128, "transport_lost"),
    ("DISCONNECT", 0, "stopped"),
])
async def test_v2_reason_code_clears_session_before_keyed_refresh(
    api, monkeypatch, packet, code, category
):
    from unittest.mock import Mock

    from paho.mqtt.packettypes import PacketTypes
    from paho.mqtt.reasoncodes import ReasonCode

    from piphi_network_bambu_lab.mqtt_client import PrinterMqttSession

    offline, failures, client = Mock(), [], Mock()
    session = PrinterMqttSession(
        host="printer.test", serial="ABC123456", access_code="test",
        on_report=lambda _: None, on_offline=offline, on_failure=failures.append,
    )
    session._client = client
    monkeypatch.setitem(state._sessions, "first-private", session)
    reason = ReasonCode(getattr(PacketTypes, packet), identifier=code)
    if packet == "CONNACK":
        session._handle_connect(client, None, None, reason, None)
        with pytest.raises(ConnectionError, match=category):
            await session.wait_ready(timeout=0.1)
    else:
        session.connected = True
        session._handle_paho_disconnect(client, None, None, reason, None)
        offline.assert_called_once()
    assert not session.connected
    assert failures == ([] if category == "stopped" else [category])
    for replayed in (False, True):
        body = (await refresh(api, config_id="first-private")).json()
        assert body["ok"] is False and body["replayed"] is replayed
    client.publish.assert_not_called()


async def test_failed_ledger_write_fences_published_request(api, monkeypatch, mock_mqtt):
    from unittest.mock import AsyncMock

    monkeypatch.setattr(state.automations.idempotency_store, "put",
                        AsyncMock(side_effect=RuntimeError("private storage error")))
    for _ in range(2):
        reply = await refresh(api, config_id="other")
        assert reply.status_code == 200 and reply.json()["delivery_status"] == "ambiguous"
        assert not reply.json()["retryable"] and not reply.json()["ok"]
        assert "private storage" not in reply.text
    assert mock_mqtt.instances[1].requests == 1


@pytest.mark.parametrize("registered", [True, False])
@pytest.mark.parametrize("wrong", ["config", "device", "both"])
async def test_replay_bound_to_retained_target_without_requiring_registration(
    api, mock_mqtt, registered, wrong
):
    first = state.registry.get("first-private")["device_id"]
    other = state.registry.get("other")["device_id"]
    sent = await refresh(api, config_id="first-private")
    assert sent.json()["requested"] is True
    store = state.automations.idempotency_store
    saved = await store.get("refresh:done")
    assert saved.result["config_id"] == "first-private"
    assert saved.result["device_id"] == first
    if not registered:
        await state.remove_config("first-private")
        await state.remove_config("other")
    state.automations.idempotency_store = SQLiteAutomationIdempotencyStore(store.path)
    target = {"config_id": "first-private" if wrong == "device" else "other"}
    if wrong != "config":
        target["device_id"] = other
    rejected = await refresh(api, target=target)
    body = rejected.json()
    assert body["status"] == "failed" and body["retryable"] is False
    assert body["result"] == {} and "requested" not in body
    assert "first-private" not in rejected.text and first not in rejected.text
    for device in [{}, {"device_id": first}]:
        matching = await api.post(
            "/command",
            json={
                "command": "refresh",
                "target": {"config_id": "first-private", **device},
                "idempotency_key": "done",
            },
        )
        assert matching.json() == {**sent.json(), "replayed": True}
    assert [session.requests for session in mock_mqtt.instances] == [1, 0]


@pytest.mark.parametrize("field", ["config_id", "device_id"])
async def test_conflicting_targets_never_claim_or_dispatch(api, mock_mqtt, field):
    first = state.registry.get("first-private")["device_id"]
    response = await refresh(
        api, config_id="first-private", device_id=first, target={field: "different"}
    )
    assert response.status_code == 400
    assert await state.automations.idempotency_store.get("refresh:done") is None
    assert not any(session.requests for session in mock_mqtt.instances)


@pytest.mark.parametrize("requested_device", ["omitted", "original", "replacement"])
async def test_reassigned_printer_blocks_historical_replay(api, mock_mqtt, requested_device):
    original = state.runtime_data.configs["first-private"]
    sent = (await refresh(api, config_id=original.id)).json()
    await state.remove_config(original.id)
    await state.apply_config(original.model_copy(update={"serial": "XYZ123456"}))
    replacement = state.registry.get(original.id)["device_id"]
    assert replacement != sent["device_id"]
    target = {"config_id": original.id}
    if requested_device != "omitted":
        target["device_id"] = sent["device_id"] if requested_device == "original" else replacement
    rejected = await refresh(api, target=target)
    assert rejected.json()["status"] == "failed"
    assert rejected.json()["result"] == {}
    assert sent["device_id"] not in rejected.text and replacement not in rejected.text
    await state.remove_config(original.id)
    retained = await refresh(api, config_id=original.id)
    assert retained.json() == {**sent, "replayed": True}
    assert [session.requests for session in mock_mqtt.instances] == [1, 0, 0]


@pytest.mark.parametrize("template", [" {}", "{} ", "{}\n", "prefix\t{}", "a b", "\u2003{}"])
async def test_unregistered_replay_rejects_whitespace_in_saved_device(api, mock_mqtt, template):
    await refresh(api, config_id="first-private")
    await state.remove_config("first-private")
    store = state.automations.idempotency_store
    saved = await store.get("refresh:done")
    device = saved.result["device_id"]
    saved.result["device_id"] = template.format(device)
    await store.put("refresh:done", saved)
    response = await refresh(api, config_id="first-private")
    assert response.json()["status"] == "failed"
    assert device not in response.text and "requested" not in response.json()
    assert [session.requests for session in mock_mqtt.instances] == [1, 0]


@pytest.mark.parametrize("requested", [True, False])
async def test_replay_requires_handler_reason_for_requested_flag(api, mock_mqtt, requested):
    if not requested:
        state._sessions.pop("first-private").stop()
    sent = (await refresh(api, config_id="first-private")).json()
    assert sent["requested"] is requested
    assert sent["ok"] is requested
    assert sent["status"] == ("success" if requested else "failed")
    await state.remove_config("first-private")
    matching = await refresh(api, config_id="first-private")
    assert matching.json() == {**sent, "replayed": True}
    store = state.automations.idempotency_store
    saved = await store.get("refresh:done")
    saved.result["reason"] = "printer_offline_or_refresh_rate_limited" if requested else None
    await store.put("refresh:done", saved)
    rejected = await refresh(api, config_id="first-private")
    assert rejected.json()["status"] == "failed"
    assert "requested" not in rejected.json()
    assert [session.requests for session in mock_mqtt.instances] == [int(requested), 0]


@pytest.mark.parametrize("outcome", ["rate_limit", "publish_error", "exception"])
async def test_refresh_refusal_or_uncertainty_never_republishes(api, monkeypatch, outcome):
    from unittest.mock import Mock

    from piphi_network_bambu_lab.mqtt_client import PrinterMqttSession

    session = PrinterMqttSession(
        host="printer.test", serial="ABC123456", access_code="test",
        on_report=lambda _: None, on_offline=lambda: None,
    )
    session.connected = True
    client = Mock()
    session._client = client
    if outcome == "rate_limit":
        client.publish.return_value.rc = 0
        assert session.request_full_status() is True
        client.publish.reset_mock()
    elif outcome == "exception":
        client.publish.side_effect = OSError("private transport details")
    else:
        client.publish.return_value.rc = 4
    monkeypatch.setitem(state._sessions, "first-private", session)
    for replayed in (False, True):
        response = await refresh(api, config_id="first-private")
        body = response.json()
        assert body["status"] == "failed" and body["ok"] is False
        assert body["retryable"] is False and body["replayed"] is replayed
        assert "private transport" not in response.text
        if outcome == "rate_limit":
            assert response.status_code == 422
        else:
            assert body["delivery_status"] == "ambiguous"
    assert client.publish.call_count == int(outcome != "rate_limit")


async def test_old_requested_false_success_is_not_replayed_as_acceptance(api, mock_mqtt):
    await state.automations.idempotency_store.put("refresh:done", AutomationActionResult.success(
        command="refresh", config_id="other", device_id=state.registry.get("other")["device_id"],
        requested=False, reason="printer_offline_or_refresh_rate_limited",
    ))
    response = await refresh(api, config_id="other")
    assert response.json()["status"] == "failed" and response.json()["ok"] is False
    assert not any(session.requests for session in mock_mqtt.instances)


@pytest.mark.parametrize("field", ["config_id", "device_id", "command", "reason", "requested"])
async def test_incomplete_stored_success_cannot_be_projected(api, mock_mqtt, field):
    device = state.registry.get("first-private")["device_id"]
    result = {
        "config_id": "first-private",
        "device_id": device,
        "command": "refresh",
        "requested": True,
        "reason": None,
    }
    del result[field]
    await state.automations.idempotency_store.put(
        "refresh:done", AutomationActionResult.success(result)
    )
    response = await refresh(api, config_id="first-private", device_id=device)
    assert response.json()["status"] == "failed"
    assert "requested" not in response.text and device not in response.text
    assert not any(session.requests for session in mock_mqtt.instances)


async def test_cached_failure_does_not_expose_previous_target(api, mock_mqtt):
    await refresh(api, config_id="absent-private")
    response = await refresh(api, config_id="other")
    assert response.json()["status"] == "failed"
    assert "absent-private" not in response.text
    assert not any(session.requests for session in mock_mqtt.instances)


async def test_concurrent_targets_share_one_claim_and_only_winner_gets_success(api, mock_mqtt):
    configs = ["first-private", "other"]
    replies = await asyncio.gather(*(refresh(api, config_id=key) for key in configs))
    winner = next(i for i, response in enumerate(replies) if response.json()["status"] == "success")
    assert replies[winner].json()["config_id"] == configs[winner]
    loser = replies[1 - winner]
    assert loser.json()["status"] == "failed"
    assert configs[winner] not in loser.text
    assert sum(session.requests for session in mock_mqtt.instances) == 1


async def test_corrupt_nested_result_cannot_override_projected_replay(api, mock_mqtt):
    device = state.registry.get("other")["device_id"]
    await state.automations.idempotency_store.put(
        "refresh:done",
        AutomationActionResult.success(
            {
                "config_id": "other",
                "device_id": device,
                "command": "refresh",
                "requested": True,
                "result": {"config_id": "first-private"},
            }
        ),
    )
    response = await refresh(api, config_id="other")
    assert "first-private" not in response.text
    assert response.json()["status"] == "failed"
    assert not any(session.requests for session in mock_mqtt.instances)


async def test_invalid_auth_cannot_read_a_retained_success(api, mock_mqtt):
    await refresh(api, config_id="first-private")
    response = await api.post(
        "/command",
        headers={TOKEN: "wrong", KEY: "done"},
        json={"command": "refresh", "config_id": "first-private"},
    )
    assert response.status_code == 401
    assert "first-private" not in response.text
    assert [session.requests for session in mock_mqtt.instances] == [1, 0]


@pytest.mark.parametrize("damage", ["lost", "corrupt"])
async def test_unkeyed_refresh_also_fails_closed_on_ledger_loss(api, mock_mqtt, tmp_path, damage):
    payload = {"command": "refresh", "config_id": "other"}
    assert (await api.post("/command", json=payload)).json()["requested"] is True
    ledger = tmp_path / "actions.sqlite3"
    if damage == "lost":
        ledger.unlink()
    else:
        ledger.write_bytes(b"invalid sqlite" * 100)
    assert (await api.post("/command", json=payload)).json()["status"] == "failed"
    assert [session.requests for session in mock_mqtt.instances] == [0, 1]


async def test_uncertain_claim_survives_both_targets_and_bad_auth(api, mock_mqtt):
    assert await state.automations.idempotency_store.claim("refresh:uncertain")
    for key in ("uncertain", "new"):
        denied = await api.post(
            "/command",
            headers={TOKEN: "wrong", KEY: key},
            json={"command": "refresh", "config_id": "other"},
        )
        assert denied.status_code == 401
    assert await state.automations.idempotency_store.get("refresh:new") is None
    for config in ("first-private", "other"):
        response = await refresh(api, "uncertain", config_id=config)
        body = response.json()
        assert body["status"] == "failed" and body["replayed"] and not body["retryable"]
        assert body["metadata"]["delivery_status"] == "ambiguous"
    assert not any(session.requests for session in mock_mqtt.instances)


@pytest.mark.parametrize("damage", ["lost", "corrupt", "bad_json", "missing_store"])
async def test_unreadable_ledger_never_resends(api, mock_mqtt, tmp_path, damage):
    await refresh(api, config_id="first-private")
    ledger = tmp_path / "actions.sqlite3"
    if damage == "lost":
        ledger.unlink()
    elif damage == "corrupt":
        ledger.write_bytes(b"invalid sqlite" * 100)
    elif damage == "missing_store":
        state.automations.idempotency_store = None
    else:
        with closing(sqlite3.connect(ledger)) as db, db:
            db.execute("UPDATE automation_action_delivery SET result_json = 'invalid-private'")
    response = await refresh(api, config_id="first-private")
    assert response.json()["status"] == "failed"
    assert response.json()["retryable"] is False
    assert "invalid-private" not in response.text
    assert [session.requests for session in mock_mqtt.instances] == [1, 0]
