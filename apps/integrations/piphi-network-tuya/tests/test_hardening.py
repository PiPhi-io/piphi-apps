from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from piphi_network_tuya import state, tuya
from piphi_network_tuya.main import app
from piphi_network_tuya.schemas import TuyaDeviceConfig

from fakes import ControlledClock, NetworkDisabledCloudTransport, NetworkDisabledLanTransport

ROOT = Path(__file__).resolve().parents[1]


def config(**updates) -> TuyaDeviceConfig:
    values = {
        "id": "cfg-1",
        "config_id": "cfg-1",
        "device_id": "cfg-1",
        "integration_id": "piphi-network-tuya",
        "host": "192.0.2.10",
        "tuya_device_id": "device-stable-id",
        "local_key": "local-key-canary",
        "device_type": "plug",
    }
    values.update(updates)
    return TuyaDeviceConfig.model_validate(values)


@pytest.mark.anyio
async def test_operational_routes_fail_closed(monkeypatch) -> None:
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/diagnostics")).status_code == 503

    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "route-secret")
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/entities")).status_code == 401
        duplicate = [("X-PiPhi-Integration-Token", value) for value in ("route-secret", "other")]
        assert (await client.get("/state", headers=duplicate)).status_code == 401
        assert (
            await client.get(
                "/entities",
                headers={"X-PiPhi-Integration-Token": "route-secret"},
            )
        ).status_code == 200


@pytest.mark.anyio
async def test_raw_dps_never_become_normal_metrics() -> None:
    class Device:
        def status(self):
            return {"dps": {"1": True, "18": 120, "19": 82, "20": 1194}}

        def close(self):
            return None

    snapshot = await tuya.read_device_status(config(), device=Device())
    assert snapshot.metrics["power"] is True
    assert snapshot.metrics["power_w"] == 8.2
    assert not any(name[3:].isdigit() for name in snapshot.metrics if name.startswith("dp_"))
    assert not any(name[3:].isdigit() for name in snapshot.units if name.startswith("dp_"))


def test_every_consequential_write_fails_closed_without_exact_mapping() -> None:
    device_types = [
        "plug",
        "switch",
        "light",
        "fan",
        "cover",
        "climate",
        "humidifier",
        "air_purifier",
        "device",
    ]
    for device_type in device_types:
        candidate = config(device_type=device_type)
        for command in sorted(state._MUTATING_COMMANDS):
            with pytest.raises(tuya.TuyaClientError):
                state.ensure_command_allowed(candidate, command)
        state.ensure_command_allowed(candidate, "refresh")


def test_identity_and_redaction_invariants_across_generated_values() -> None:
    original = state.make_entry(config())
    changed = state.make_entry(
        config(host="192.0.2.99", local_key="rotated-key", alias="Renamed")
    )
    assert original["device_id"] == changed["device_id"]

    for index in range(128):
        secret = f"property-secret-{index:03d}-+/="
        payload = {
            "local_key": secret,
            "nested": [{"apiSecret": secret}, f"prefix:{secret}:suffix"],
        }
        serialized = json.dumps(state.redact_sensitive(payload))
        assert secret not in serialized
        assert "***redacted***" in serialized


@pytest.mark.anyio
async def test_failed_key_rotation_is_transactional(monkeypatch) -> None:
    existing = state.make_entry(config(local_key="working-key"))
    state.registry.set("cfg-1", existing)
    existing_session = SimpleNamespace(device=object())
    state.device_sessions["cfg-1"] = existing_session

    class Candidate:
        closed = False

    candidate = Candidate()
    monkeypatch.setattr(state, "open_persistent_device", lambda _config: candidate)
    monkeypatch.setattr(state, "close_device", lambda device: setattr(device, "closed", True))

    async def reject(_config, *, device=None):
        raise tuya.TuyaClientError("bad key rotated-key-canary")

    monkeypatch.setattr(state, "read_device_status", reject)
    with pytest.raises(tuya.TuyaClientError):
        await state.apply_config(config(local_key="rotated-key-canary"))

    assert state.registry.get("cfg-1") is existing
    assert state.device_sessions["cfg-1"] is existing_session
    assert candidate.closed is True


@pytest.mark.anyio
async def test_last_good_is_bounded_stale_then_unavailable(monkeypatch) -> None:
    clock = ControlledClock()
    monkeypatch.setattr(state, "_now", clock.now)
    entry = state.make_entry(config())
    entry["latest_metrics"] = {"connected": True, "power": True}
    entry["latest_units"] = {"connected": "bool", "power": "bool"}
    entry["runtime_status"]["last_success_at"] = clock.now().isoformat()
    state.registry.set("cfg-1", entry)

    async def fail(_entry, _operation):
        raise tuya.TuyaClientError("LAN unavailable")

    monkeypatch.setattr(state, "_with_persistent_session", fail)
    first = await state.refresh_entry(entry)
    assert first["availability"] == "stale"
    assert first["power"] is True

    clock.advance(seconds=901)
    second = await state.refresh_entry(entry)
    assert second["availability"] == "unavailable"
    assert second["stale"] is False
    assert "power" not in second
    assert "power" not in state.registry.state_snapshots["cfg-1"]["state"]
    assert entry["latest_metrics"] == {"connected": False, "stale": False}
    assert entry["latest_units"] == {"connected": "bool", "stale": "bool"}


@pytest.mark.anyio
async def test_failed_poll_never_republishes_measurements(monkeypatch) -> None:
    entry = state.make_entry(config())
    entry["latest_metrics"] = {"power": True, "connected": True}
    entry["runtime_status"]["last_success_at"] = state._utc_now()
    monkeypatch.setattr(state.registry, "entries", {"cfg-1": entry})
    monkeypatch.setattr(state.registry, "state_snapshots", {})
    monkeypatch.setattr(state, "emit_runtime_event", lambda *args, **kwargs: None)
    sent = []

    async def fail(*args):
        raise tuya.TuyaClientError("offline")

    async def tick(seconds):
        if entry["runtime_status"]["consecutive_failures"]:
            raise asyncio.CancelledError

    monkeypatch.setattr(state, "_with_persistent_session", fail)
    monkeypatch.setattr(state, "asyncio", SimpleNamespace(sleep=tick, CancelledError=asyncio.CancelledError))
    monkeypatch.setattr(state, "_schedule_latest_telemetry", lambda e: sent.append(e["latest_metrics"]))
    with pytest.raises(asyncio.CancelledError):
        await state._poll_entry_loop("cfg-1")
    assert all("power" not in metrics for metrics in sent)
    assert state.registry.state_snapshots["cfg-1"]["state"]["power"] is True


@pytest.mark.anyio
@pytest.mark.parametrize("device_type,dps", [
    ("plug", {"18": 25}), ("switch", {"1": True}), ("switch", {"1": True, "2": 1}),
    ("fan", {"1": True, "3": 2}), ("light", {"20": True, "1": True}),
])
async def test_refresh_requires_configured_switch(device_type, dps) -> None:
    candidate = config(device_type=device_type, switch=2)
    device = SimpleNamespace(status=lambda: {"dps": dps})
    with pytest.raises(tuya.TuyaClientError):
        await tuya.read_device_status(candidate, device=device)
    with pytest.raises(tuya.TuyaClientError):
        await tuya.execute_command(candidate, "refresh", device=device)
    dps["2"] = False
    snapshot = await tuya.read_device_status(candidate, device=device)
    assert snapshot.metrics["power"] is False


@pytest.mark.anyio
@pytest.mark.parametrize("device_type,dps,metric,expected", [
    ("light", {"20": True}, "power", True),
    ("cover", {"1": "stop"}, "motion_state", "stopped"),
])
async def test_refresh_preserves_family_defaults(device_type, dps, metric, expected) -> None:
    entry = state.make_entry(config(device_type=device_type))
    saved = TuyaDeviceConfig.model_validate(entry["config"])
    device = SimpleNamespace(status=lambda: {"dps": dps})
    snapshot = await tuya.read_device_status(saved, device=device)
    assert snapshot.metrics[metric] == expected


@pytest.mark.anyio
async def test_refresh_late_success_cannot_overwrite_reconfigured_device(monkeypatch) -> None:
    entry = state.make_entry(config())
    replacement = state.make_entry(config(switch=2))
    old = state.TuyaDeviceSession(device=object(), lock=asyncio.Lock())
    new = state.TuyaDeviceSession(device=object(), lock=asyncio.Lock())
    monkeypatch.setattr(state.registry, "entries", {"cfg-1": entry})
    monkeypatch.setattr(state.registry, "state_snapshots", {})
    monkeypatch.setattr(state, "device_sessions", {"cfg-1": old})

    async def read(_config, *, device):
        state.registry.set("cfg-1", replacement)
        state.device_sessions["cfg-1"] = new
        state.registry.update_state("cfg-1", {"power": False}, device_id="cfg-1")
        return SimpleNamespace(metrics={"connected": True, "power": True}, units={})

    monkeypatch.setattr(state, "read_device_status", read)
    with pytest.raises(tuya.TuyaClientError):
        await state.refresh_entry(entry)
    assert state.registry.state_snapshots["cfg-1"]["state"] == {"power": False}
    assert state.device_sessions["cfg-1"] is new


@pytest.mark.anyio
@pytest.mark.parametrize("replace_during", ["waiting", "reading"])
async def test_refresh_does_not_use_or_close_replaced_session(monkeypatch, replace_during) -> None:
    entry = state.make_entry(config())
    monkeypatch.setattr(state.registry, "entries", {"cfg-1": entry})
    monkeypatch.setattr(state.registry, "state_snapshots", {})
    monkeypatch.setattr(state, "emit_runtime_event", lambda *args, **kwargs: None)
    old = state.TuyaDeviceSession(device=object(), lock=asyncio.Lock())
    new = state.TuyaDeviceSession(device=object(), lock=asyncio.Lock())
    monkeypatch.setattr(state, "device_sessions", {"cfg-1": old})
    closed, reads = [], []
    monkeypatch.setattr(state, "close_device", closed.append)
    monkeypatch.setattr(state, "open_persistent_device", lambda _: pytest.fail("unexpected reopen"))
    started, resume = asyncio.Event(), asyncio.Event()

    async def read(_config, *, device):
        reads.append(device)
        if device is old.device:
            started.set()
            await resume.wait()
            raise ConnectionError("retired")
        return SimpleNamespace(metrics={"connected": True, "power": False}, units={})

    monkeypatch.setattr(state, "read_device_status", read)
    async with asyncio.timeout(3):
        if replace_during == "waiting":
            await old.lock.acquire()
        task = asyncio.create_task(state.refresh_entry(entry))
        if replace_during == "waiting":
            await asyncio.sleep(0)
            old.lock.release()
        else:
            await started.wait()
        state.device_sessions["cfg-1"] = new
        resume.set()
        result = await task
    assert result["connected"] is True
    assert reads == ([new.device] if replace_during == "waiting" else [old.device, new.device])
    assert not closed and state.device_sessions["cfg-1"] is new


@pytest.mark.anyio
@pytest.mark.parametrize("payload", [
    None, {}, {"dps": {}}, {"dps": {"1": None}},
    {"Error": "private-provider-detail", "Err": "901", "dps": {"1": True}},
    {"result": {"success": False, "dps": {"1": True}}},
    {"result": {"Err": "904", "dps": {"1": False}}},
    {"connected": False, "dps": {"1": True}},
    {"result": {"stale": True, "dps": {"1": True}}},
    {"dps": {"Error": "private-provider-detail"}},
])
async def test_invalid_status_is_not_connected(payload) -> None:
    with pytest.raises(tuya.TuyaClientError) as error:
        await tuya.read_device_status(config(), device=SimpleNamespace(status=lambda: payload))
    assert "private-provider-detail" not in str(error.value)


@pytest.mark.anyio
@pytest.mark.parametrize("failure", [ConnectionError("offline"), {"Error": "offline", "dps": {"1": True}}])
async def test_managed_refresh_requires_live_read(monkeypatch, failure) -> None:
    monkeypatch.setattr(state.runtime.auth, "container_id", None)
    monkeypatch.setattr(state.runtime.auth, "internal_token", None)
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", "managed")
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "instance")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    headers = {"X-Container-Id": "instance", "X-PiPhi-Integration-Token": "test-token"}
    entry = state.make_entry(config())
    monkeypatch.setattr(state.registry, "entries", {"cfg-1": entry})
    monkeypatch.setattr(state.registry, "state_snapshots", {})
    monkeypatch.setattr(state, "device_sessions", {})
    monkeypatch.setattr(state, "emit_runtime_event", lambda *a, **kw: events.append(a[0]))
    monkeypatch.setattr(state, "_schedule_latest_telemetry", lambda e: queued.append(e))
    events, queued = [], []
    payload = {"result": {"dps": {"1": False}}}

    def status():
        if isinstance(payload, Exception):
            raise payload
        return payload

    monkeypatch.setattr(state, "open_persistent_device", lambda *_: SimpleNamespace(status=status))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        url = "/state?refresh=true&refresh_request_id="
        assert (await client.get(url + "unauthorized")).status_code == 401
        assert not events
        first = (await client.get(url + "live", headers=headers)).json()
        assert first["refresh"]["performed"] is True
        assert first["state_snapshots"]["cfg-1"]["state"]["power"] is False
        events.clear()
        queued.clear()
        payload = failure
        failed = (await client.get(url + "offline", headers=headers)).json()
        assert failed["refresh"]["status"] == "failed"
        assert failed["refresh"]["performed"] is False
        cached = failed["state_snapshots"]["cfg-1"]["state"]
        assert cached["power"] is False and cached["connected"] is False and cached["stale"]
        with pytest.raises(tuya.TuyaClientError):
            await state.execute_command_for_entry(entry, "refresh")
        response = await client.post("/command", headers=headers, json={"config_id": "cfg-1", "command": "refresh"})
        assert response.status_code in (409, 503)
        assert response.json()["detail"]["ok"] is False
        assert "tuya.command.executed" not in events
        assert not queued


@pytest.mark.anyio
async def test_partial_refresh_updates_live_devices_but_fails_receipt(monkeypatch) -> None:
    entries = {"offline": {"connected": False}, "live": {"connected": True}}
    queued = []

    async def refresh(entry):
        return entry

    monkeypatch.setattr(state.registry, "entries", entries)
    monkeypatch.setattr(state, "refresh_entry", refresh)
    monkeypatch.setattr(state, "_schedule_latest_telemetry", queued.append)
    with pytest.raises(tuya.TuyaClientError):
        await state.refresh_all_entries()
    assert queued == [{"connected": True}]
    entries.clear()
    with pytest.raises(tuya.TuyaClientError):
        await state.refresh_all_entries()


@pytest.mark.anyio
@pytest.mark.parametrize("readback,expected_calls", [
    ({"connected": True, "power": False}, ["turn_on", "turn_off"]),
    ({"connected": False, "power": True, "stale": False}, ["turn_on"]),
    ({"connected": True, "power": True, "stale": True}, ["turn_on"]),
])
async def test_post_write_verification_rolls_back(monkeypatch, readback, expected_calls) -> None:
    candidate = config(certified_mapping_id="simulator.tuya-plug-v1")
    mapping = {
        "device_type": "plug",
        "config": {"switch": 1},
        "commands": ["turn_on", "turn_off"],
        "verification": {
            "turn_on": {"metric": "power", "expected": True, "rollback": "turn_off"}
        },
    }
    monkeypatch.setitem(state.CERTIFIED_WRITE_MAPPINGS, "simulator.tuya-plug-v1", mapping)
    entry = state.make_entry(candidate)
    state.registry.set("cfg-1", entry)
    state.registry.update_state("cfg-1", {"power": False}, device_id="cfg-1")
    calls: list[str] = []

    async def execute(_config, command, _args, *, device=None):
        calls.append(command)
        return SimpleNamespace(raw={"dps": {"1": command == "turn_on"}})

    async def session(_entry, operation):
        return await operation(SimpleNamespace(device=object()), 0)

    async def refresh(_entry):
        return readback

    monkeypatch.setattr(state, "execute_command", execute)
    monkeypatch.setattr(state, "_with_persistent_session", session)
    monkeypatch.setattr(state, "refresh_entry", refresh)

    with pytest.raises(tuya.TuyaClientError, match="Post-write verification"):
        await state.execute_command_for_entry(entry, "turn_on")
    assert calls == expected_calls


@pytest.mark.anyio
async def test_network_disabled_fakes_and_fixture_provenance() -> None:
    lan = NetworkDisabledLanTransport([{"power": True}, ConnectionError("lost")])
    assert await lan.status() == {"power": True}
    with pytest.raises(ConnectionError):
        await lan.status()
    await lan.command("refresh", {})
    assert lan.writes == [("refresh", {})]

    cloud = NetworkDisabledCloudTransport([{"id": "device-1", "local_key": "secret"}])
    assert (await cloud.discover())[0]["id"] == "device-1"
    assert cloud.calls == 1

    fixture = json.loads(
        (ROOT / "tests/fixtures/certified-model-style.json").read_text()
    )
    assert fixture["qualification"] == "simulator_only"
    assert fixture["certification"] == "not_physical_hardware"
    assert fixture["provenance"]["contains_real_credentials"] is False


def test_quality_ledger_maps_all_current_ha_rules() -> None:
    ledger = json.loads((ROOT / "quality-scale.yaml").read_text())
    assert len(ledger["rules"]) == 54
    assert ledger["target_tier"] == "bronze"
    assert "not Home Assistant certification" in ledger["claim"]


def test_capability_catalog_has_no_cross_model_or_raw_dps_leakage() -> None:
    catalog = json.loads((ROOT / "capability-catalog.json").read_text())
    families = {item["id"]: item for item in catalog["families"]}
    assert families["raw_dps"]["status"] == "excluded"
    assert families["cloud_runtime_control"]["status"] == "excluded"
    for item in catalog["families"]:
        if item.get("status") == "implemented_read":
            assert item["actions"] == ["refresh"]
            assert all(not capability.startswith("dp_") for capability in item["state"])


def test_duplicate_discovery_records_are_deduplicated_by_stable_device_id() -> None:
    devices = [
        {"tuya_device_id": "same-device", "host": "192.0.2.1"},
        {"tuya_device_id": "SAME-DEVICE", "host": "192.0.2.2"},
    ]
    filtered = tuya._filter_discovered_devices(devices, {})
    assert filtered == [devices[0]]


def test_sleepy_devices_have_a_bounded_non_waking_poll_floor() -> None:
    assert state._effective_poll_interval(config(poll_interval_seconds=10)) == 10
    assert (
        state._effective_poll_interval(
            config(poll_interval_seconds=10, sleepy_device=True)
        )
        == 300
    )
