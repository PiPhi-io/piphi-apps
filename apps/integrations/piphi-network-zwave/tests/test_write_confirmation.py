import asyncio
import json
from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from conftest import FakeSidecarClient, NODE_2_HASH, peer_hash
from piphi_network_zwave import state
from piphi_network_zwave.main import app
from piphi_network_zwave.sidecar_client import SidecarError

pytestmark = pytest.mark.anyio
DEVICE = f"zwave-{'b' * 64}-node-{NODE_2_HASH}-endpoint-0"
KEY = "X-PiPhi-Idempotency-Key"
BODY = {"command": "set_switch", "target": {"config_id": "write-test", "device_id": DEVICE},
        "params": {"value": True}}


class ReportingPeer(FakeSidecarClient):
    mode = "confirmed"
    reported = None

    async def command(self, **kwargs):
        result = await super().command(**kwargs)
        if self.mode == "timeout":
            raise SidecarError("sensitive transport detail")
        self.reported = "2026-12-18T12:00:02Z"
        if kwargs["command"] == "refresh_node_values":
            return {"status": "success", "values_refreshed": True, "node_id": kwargs["params"]["node_id"],
                    "command": "refresh_node_values", "config_id": kwargs["config_id"], "replayed": False}
        return {**result, "outcome": "confirmed", "replayed": self.mode == "old_ack",
                "accepted_value": self.mode != "wrong_ack", "node_id": 2, "value_id": kwargs["params"]["value_id"]}

    async def snapshot(self):
        snap = await super().snapshot()
        if self.mode != "missing_reconnect":
            snap["controller"]["reconnectCount"] = 0
        if self.mode == "missing_identity":
            del snap["nodes"][0]["values"][0]["identity_hash"]
        if self.mode == "missing_target_identity":
            del snap["nodes"][0]["values"][1]["identity_hash"]
        if self.mode == "changed_target" and self.reported:
            snap["nodes"][0]["values"][1]["identity_hash"] = "f" * 64
        if self.mode == "swap":
            snap["controller"]["controllerIdentityHash"] = "e" * 64
        if self.mode == "rewind":
            snap["latest_sequence"] = 1
        snap["generated_at"] = "2026-12-18T12:00:03Z" if self.reported else "2026-12-18T12:00:00Z"
        if self.mode == "unchanged_time":
            snap["nodes"][0]["values"][0]["updated_at"] = "2026-12-18T12:00:02Z"
        if self.reported:
            if self.mode == "snapshot_failed":
                raise SidecarError("sensitive snapshot detail")
            snap["latest_sequence"] = 5
            if self.mode in {"hole", "reversed", "ordered"}:
                snap["latest_sequence"] = 6
            current = snap["nodes"][0]["values"][0]
            current["value"] = False if self.mode == "mismatch" else True
            current["updated_at"] = "2020-01-01T00:00:00Z" if self.mode == "stale" else self.reported
            if self.mode == "changed_controller":
                snap["controller"]["networkIdentityHash"] = "f" * 64
        return snap

    async def events(self, *, after, limit=500):
        replay = await super().events(after=after, limit=limit)
        if self.reported and after < 5 and self.mode != "no_report":
            replay.update(next_cursor=5, latest_sequence=5, gap=self.mode == "gap")
            replay["events"] = [{
                "sequence": 5, "event_type": "node.value_updated", "source": "zwave-js",
                "occurred_at": self.reported, "node_id": 5 if self.mode == "wrong_node" else 2,
                "endpoint": 0, "command_class": 37,
                "value_id": {"command_class": 37, "endpoint": 0,
                             "property": "targetValue" if self.mode == "echo" else "currentValue"},
                "payload": {"newValue": True, "source": "driver" if self.mode == "optimistic" else "node"},
            }]
            if self.mode in {"hole", "reversed", "ordered"}:
                replay.update(next_cursor=6, latest_sequence=6)
                replay["events"][0]["sequence"] = 6
                if self.mode != "hole":
                    replay["events"].insert(int(self.mode == "reversed"), {"sequence": 5, "event_type": "other"})
            if self.mode == "duplicate":
                replay["events"] *= 2
        return replay


@pytest.fixture
async def configured(monkeypatch, core_headers):
    clock = Mock()
    clock.now.return_value = datetime(2026, 12, 18, 12, 0, 1, tzinfo=UTC)
    monkeypatch.setattr(state, "datetime", clock)
    peer = ReportingPeer()
    peer.reset()
    monkeypatch.setattr(state, "client_factory", lambda: peer)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                 headers=core_headers) as client:
        assert (await client.post("/config", json={"id": "write-test"})).status_code == 200
        try:
            yield client, peer
        finally:
            await client.post("/deconfigure/write-test")


@pytest.mark.parametrize("mode", [
    "confirmed", "timeout", "snapshot_failed", "no_report", "echo", "stale", "optimistic",
    "mismatch", "wrong_node", "changed_controller", "gap", "wrong_ack", "old_ack", "unchanged_time",
    "missing_reconnect", "hole", "reversed", "duplicate", "ordered", "changed_target",
])
async def test_write_truth_and_replay(configured, mode):
    client, peer = configured
    peer.mode = mode
    key = str(uuid4())
    before = list(state.registry.recent_events)
    for replayed in (False, True):
        response = await client.post("/command", headers={KEY: key}, json=BODY)
        assert response.status_code == 200
        assert "sensitive" not in response.text
        body = response.json()
        assert body["retryable"] is False
        assert body["replayed"] is replayed
        assert body["ok"] is body["confirmed"] is False, body
        assert body["delivery_status"] == "ambiguous"
        assert body["outcome"] in {"pending", "unknown"}
        assert bool(body["metadata"].get("state_observed")) == (mode in {"confirmed", "ordered"})
        if mode in {"timeout", "snapshot_failed"}:
            assert body["outcome"] == "unknown"
    assert [call["idempotency_key"] for call in peer.commands] == [key]
    completions = [event for event in state.registry.recent_events
                   if event not in before and event["event_type"] == "zwave.command.completed"]
    assert not completions


async def test_write_key_conflicts_do_not_replay_or_submit(configured):
    client, peer = configured
    key = str(uuid4())
    await client.post("/command", headers={KEY: key}, json=BODY)
    for change in ({"params": {"value": False}}, {"target": {**BODY["target"], "config_id": "another"}},
                   {"target": {**BODY["target"], "device_id": "another"}}, {"command": "set_lock"}):
        response = await client.post("/command", headers={KEY: key}, json={**BODY, **change})
        assert response.json()["error"] == "idempotency_key_conflict"
        assert not response.json()["retryable"]
    assert len(peer.commands) == 1


async def test_write_requires_unambiguous_header(configured):
    client, peer = configured
    for headers in ([], [(KEY, "")], [(KEY, "a"), (KEY, "a")], [(KEY, "a,b")], [(KEY, "a")]):
        response = await client.post("/command", headers=headers, json={**BODY, "idempotency_key": "other"})
        assert response.status_code == 400
    assert not peer.commands


async def test_secrets_cannot_be_used_as_ledger_keys(configured, monkeypatch):
    client, peer = configured
    monkeypatch.setenv("PIPHI_ZWAVE_SIDECAR_TOKEN", "peer-only")
    for key in ("owner-token", "peer-only"):
        assert (await client.post("/command", headers={KEY: key}, json=BODY)).status_code == 400
    assert not peer.commands


async def test_ambiguous_commands_never_dispatch(configured):
    client, peer = configured
    for extra in ({"capability_id": "refresh"}, {"deviceId": "other"},
                  {"target": {**BODY["target"], "configId": "other"}},
                  {"entity_id": "other"}, {"params": {"value": True, "node_id": 5}}):
        response = await client.post("/command", headers={KEY: str(uuid4())}, json={**BODY, **extra})
        assert response.status_code == 400
    raw = json.dumps(BODY).replace('"value": true', '"value": false, "value": true')
    response = await client.post("/command", headers={KEY: str(uuid4()), "Content-Type": "application/json"},
                                 content=raw)
    assert response.status_code in {400, 422}
    assert not peer.commands


@pytest.mark.parametrize("mode", ["swap", "rewind"])
async def test_invalid_snapshot_does_not_replace_state(configured, mode):
    client, peer = configured
    supervisor = state.supervisors["write-test"]
    peer.mode = mode
    with pytest.raises((SidecarError, ValueError)):
        await supervisor.sync_snapshot(reason="poll")
    assert supervisor.cursor == 4
    assert state.find_node_model("write-test", DEVICE)
    assert (await client.post("/config", json={"id": "write-test"})).status_code == 503


async def test_replacement_waits_for_write(configured, monkeypatch):
    client, peer = configured
    started, release = asyncio.Event(), asyncio.Event()
    original = peer.command

    async def blocked(**kwargs):
        started.set()
        await release.wait()
        return await original(**kwargs)

    monkeypatch.setattr(peer, "command", blocked)
    async with asyncio.timeout(3):
        write = asyncio.create_task(client.post("/command", headers={KEY: str(uuid4())}, json=BODY))
        await started.wait()
        calls = peer.snapshot_calls
        replace = asyncio.create_task(state.apply_config(state.supervisors["write-test"].config))
        await asyncio.sleep(0)
        overlapped = peer.snapshot_calls != calls
        release.set()
        result = await write
        await replace
        assert not overlapped
        assert result.json()["metadata"]["state_observed"]
        assert not result.json()["confirmed"]


@pytest.mark.parametrize("units", [("°C", "°C"), ("°F",), ("°C", "°F")])
async def test_unsafe_setpoints_are_not_offered(units):
    snapshot = await FakeSidecarClient().snapshot()
    snapshot["nodes"][0]["values"] = [
        {"id": {"command_class": 67, "endpoint": 0, "property": "setpoint", "property_key": index},
         "identity_hash": peer_hash(NODE_2_HASH, 67, 0, "setpoint", index),
         "metadata": {"readable": True, "writeable": True, "unit": unit}, "value": 20}
        for index, unit in enumerate(units, 1)
    ]
    model = state.normalize_snapshot(snapshot, config_id="home", controller_alias=None)[0]
    assert "thermostat_setpoint_c" not in model["state"]
    with pytest.raises(ValueError):
        state.resolve_command_value(model, command="set_thermostat_setpoint", value=21)


@pytest.mark.parametrize("fault", ["missing_identity", "missing_target_identity", "duplicate_node",
                                  "duplicate_value", "forged_value", "missing_node", "changed_network",
                                  "second_writer", "coerced_endpoint"])
async def test_bad_preflight_never_submits(configured, monkeypatch, fault):
    client, peer = configured
    original = peer.snapshot
    peer.mode = fault

    async def corrupt():
        snap = await original()
        node = snap["nodes"][0]
        target = node["values"][1]
        if fault == "duplicate_node":
            snap["nodes"].append(node)
        if fault == "duplicate_value":
            node["values"].append(target)
        if fault == "forged_value":
            target["identity_hash"] = "e" * 64
        if fault == "missing_node":
            del node["identity_hash"]
        if fault == "changed_network":
            snap["controller"]["networkIdentityHash"] = "e" * 64
        if fault == "second_writer":
            node["values"][0]["metadata"]["writeable"] = True
        if fault == "coerced_endpoint":
            target["id"]["endpoint"] = False
        return snap

    monkeypatch.setattr(peer, "snapshot", corrupt)
    result = await client.post("/command", headers={KEY: str(uuid4())}, json=BODY)
    assert result.json()["outcome"] == "rejected"
    assert not peer.commands


@pytest.mark.parametrize("mode", ["timeout", "no_report"])
async def test_fence_survives_reopen_and_requires_explicit_fresh_refresh(configured, monkeypatch, mode):
    client, peer = configured
    peer.mode = mode
    original = str(uuid4())
    await client.post("/command", headers={KEY: original}, json=BODY)
    ledger = state.automations.idempotency_store
    monkeypatch.setattr(state.automations, "idempotency_store", state.SQLiteAutomationIdempotencyStore(ledger.path))
    await state.apply_config(state.supervisors["write-test"].config)
    peer.mode = "confirmed"
    result = await client.post("/command", headers={KEY: str(uuid4())}, json=BODY)
    assert result.json()["error"] == "write_reconciliation_required"
    assert len(peer.commands) == 1
    refresh = {"command": "refresh", "target": BODY["target"]}
    await client.post("/command", headers={KEY: str(uuid4())}, json=refresh)
    await client.post("/command", headers={KEY: str(uuid4())}, json=BODY)
    # A stale report cannot reconcile. Only the timeout fixture gets a fresh update.
    assert sum(call["command"] == "set_value" for call in peer.commands) == (2 if mode == "timeout" else 1)
    replay = await client.post("/command", headers={KEY: original}, json=BODY)
    assert replay.json()["replayed"] and not replay.json()["confirmed"]


async def test_interrupted_dispatch_blocks_new_key_even_after_refresh(configured, monkeypatch):
    client, peer = configured
    original = peer.command

    async def interrupt(**kwargs):
        if kwargs["command"] == "set_value":
            raise asyncio.CancelledError()
        return await original(**kwargs)

    monkeypatch.setattr(peer, "command", interrupt)
    with pytest.raises(asyncio.CancelledError):
        await state.execute_command(config_id="write-test", device_id=DEVICE, command="set_switch",
                                    args={"value": True}, idempotency_key=str(uuid4()))
    monkeypatch.setattr(peer, "command", original)
    await client.post("/command", headers={KEY: str(uuid4())}, json={"command": "refresh", "target": BODY["target"]})
    await client.post("/config", json={"id": "alias"})
    try:
        response = await client.post("/command", headers={KEY: str(uuid4())},
                                     json={**BODY, "target": {**BODY["target"], "config_id": "alias"}})
        assert response.json()["error"] == "write_reconciliation_required"
        assert [call["command"] for call in peer.commands] == ["refresh_node_values"]
    finally:
        await client.post("/deconfigure/alias")
