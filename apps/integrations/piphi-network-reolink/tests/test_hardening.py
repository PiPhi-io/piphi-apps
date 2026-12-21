from __future__ import annotations

import copy
import ipaddress
import json
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from piphi_network_reolink import state
from piphi_network_reolink.persistence import InventoryStore
from piphi_network_reolink.push import BoundedPushQueue, PushSignal
from piphi_network_reolink.reolink_client import ReolinkSetupError, _setup_error_code
from piphi_network_reolink.routes.entities import _camera_entity
from piphi_network_reolink.schemas import DeviceConfig
from piphi_network_reolink.security import SecurityPolicyError, redact, validate_local_host

FIXTURES = Path(__file__).parent / "fixtures" / "models"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class DeterministicTransport:
    def __init__(self, snapshots: list[dict], failures: list[Exception] | None = None) -> None:
        self.snapshots = [copy.deepcopy(item) for item in snapshots]
        self.failures = list(failures or [])
        self.calls = 0
        self.closed = False
        self.subscribed = False

    async def refresh(self) -> dict:
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        index = min(self.calls - 1, len(self.snapshots) - 1)
        return copy.deepcopy(self.snapshots[index])

    async def subscribe(self, _callback, _callback_id: str) -> bool:
        self.subscribed = True
        return True

    async def close(self) -> None:
        self.closed = True


@given(st.ip_addresses(v=4, network=ipaddress.ip_network("10.0.0.0/8")))
def test_private_ipv4_targets_are_permitted(address) -> None:
    assert validate_local_host(str(address)) == (str(address),)


@pytest.mark.parametrize(
    "target",
    [
        "https://192.168.1.2/path",
        "user:password@192.168.1.2",
        "127.0.0.1",
        "169.254.169.254",
        "0.0.0.0",
        "224.0.0.1",
        "8.8.8.8",
    ],
)
def test_redirect_ssrf_and_url_shaped_targets_are_denied(target: str) -> None:
    with pytest.raises(SecurityPolicyError):
        validate_local_host(target)


def test_dns_rebinding_mixed_public_answer_is_denied() -> None:
    def resolver(*_args, **_kwargs):
        return [
            (2, 1, 6, "", ("192.168.1.20", 0)),
            (2, 1, 6, "", ("8.8.8.8", 0)),
        ]

    with pytest.raises(SecurityPolicyError, match="ssrf_target_denied"):
        validate_local_host("camera.lan", resolver=resolver)


@given(st.text(alphabet=st.characters(blacklist_categories=("Cs",)), min_size=1, max_size=40))
def test_recursive_diagnostics_redaction_never_retains_secret(payload: str) -> None:
    secret = f"SENSITIVE::{payload}::END"
    document = {
        "nested": [{"password": secret}, {"authorization": f"Bearer {secret}"}],
        "safe": {"status": "offline"},
    }
    sanitized = redact(document)
    assert secret not in json.dumps(sanitized)
    assert sanitized["safe"]["status"] == "offline"


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, "invalid_auth"), (403, "insufficient_permissions"), (429, "rate_limited"), (500, "upstream_unavailable"), (503, "upstream_unavailable")],
)
def test_http_failure_classes_are_actionable_and_secret_free(status: int, expected: str) -> None:
    error = RuntimeError("must-not-leak")
    error.status = status
    assert _setup_error_code(error) == expected


def test_bounded_push_queue_deduplicates_and_applies_backpressure() -> None:
    queue = BoundedPushQueue(maxsize=1, dedupe_size=2)
    first = PushSignal("one", "event-1", {})
    assert queue.offer(first) is True
    assert queue.offer(first) is False
    assert queue.duplicates == 1
    assert queue.offer(PushSignal("one", "event-2", {})) is False
    assert queue.dropped == 1


@pytest.mark.anyio
async def test_push_transition_has_baseline_dedup_and_polling_recovery(monkeypatch) -> None:
    baseline = load_fixture("powered-doorbell.json")
    detected = copy.deepcopy(baseline)
    detected["channels"][0]["detections"]["visitor"] = True
    transport = DeterministicTransport([baseline, detected, detected])

    async def connect(**_kwargs):
        return transport

    monkeypatch.setattr(state.runtime_data, "client_connector", connect)
    config = DeviceConfig(id="doorbell-events", host="192.168.1.20", username="u", password="p")
    await state.apply_config(config)
    try:
        assert transport.subscribed is True
        entry = state.registry.get("doorbell-events")
        await state.refresh_entry(entry)
        await state.refresh_entry(entry)
        events = [event for event in state.registry.recent_events if event["event_type"] == "doorbell.pressed"]
        assert len(events) == 1
        assert "doorbell-events" in state.runtime_data.subscriptions
    finally:
        await state.remove_config("doorbell-events")


@pytest.mark.anyio
async def test_nvr_channel_identity_survives_reorder(monkeypatch) -> None:
    original = load_fixture("nvr-two-channel.json")
    reordered = copy.deepcopy(original)
    reordered["channels"] = list(reversed(reordered["channels"]))
    transport = DeterministicTransport([original, reordered])

    async def connect(**_kwargs):
        return transport

    monkeypatch.setattr(state.runtime_data, "client_connector", connect)
    await state.apply_config(DeviceConfig(id="stable-nvr", host="192.168.1.21", username="u", password="p"))
    try:
        entry = state.registry.get("stable-nvr")
        before = {_camera_entity(entry, channel)["id"] for channel in entry["channels"]}
        await state.refresh_entry(entry)
        after = {_camera_entity(entry, channel)["id"] for channel in entry["channels"]}
        assert before == after
    finally:
        await state.remove_config("stable-nvr")


@pytest.mark.anyio
async def test_duplicate_and_missing_channel_identity_fail_closed(monkeypatch) -> None:
    snapshot = load_fixture("nvr-two-channel.json")
    snapshot["channels"][1]["hardware_id"] = snapshot["channels"][0]["hardware_id"]
    transport = DeterministicTransport([snapshot])

    async def connect(**_kwargs):
        return transport

    monkeypatch.setattr(state.runtime_data, "client_connector", connect)
    with pytest.raises(Exception) as raised:
        await state.apply_config(DeviceConfig(id="duplicate-nvr", host="192.168.1.22", username="u", password="p"))
    assert raised.value.status_code == 422
    assert raised.value.detail == {"error": "duplicate_channel_identity"}
    assert transport.closed is True


@pytest.mark.anyio
async def test_battery_cadence_is_bounded_by_controlled_clock(monkeypatch) -> None:
    clock = iter([100.0, 100.0])
    monkeypatch.setattr(state.runtime_data, "monotonic", lambda: next(clock))
    snapshot = load_fixture("battery-sleeping.json")
    transport = DeterministicTransport([snapshot, snapshot])

    async def connect(**_kwargs):
        return transport

    monkeypatch.setattr(state.runtime_data, "client_connector", connect)
    await state.apply_config(DeviceConfig(id="battery", host="192.168.1.23", username="u", password="p"))
    try:
        entry = state.registry.get("battery")
        await state.refresh_entry(entry)
        assert entry["next_poll_at"] >= 100.0 + 900
    finally:
        await state.remove_config("battery")


@pytest.mark.anyio
async def test_last_good_inventory_restores_stale_without_secrets(monkeypatch, tmp_path) -> None:
    store = InventoryStore(tmp_path / "inventory.json")
    monkeypatch.setattr(state.runtime_data, "inventory_store", store)
    snapshot = load_fixture("powered-doorbell.json")
    transport = DeterministicTransport([snapshot])

    async def connect(**_kwargs):
        return transport

    monkeypatch.setattr(state.runtime_data, "client_connector", connect)
    await state.apply_config(DeviceConfig(
        id="restore-me", container_id="camera-container", host="192.168.1.24",
        username="private-user", password="private-secret",
    ))
    raw = store.path.read_text(encoding="utf-8")
    assert "private-secret" not in raw
    assert "private-user" not in raw
    await state.close_clients()
    state.registry.remove("restore-me")
    assert state.restore_inventory() == 1
    restored = state.registry.get("restore-me")
    assert restored["availability"] == "restored_stale"
    assert restored["channels"][0]["hardware_id"] == "channel-doorbell-hash"
    assert await state.remove_config("restore-me") is True
    assert "restore-me" not in store.load()


@pytest.mark.anyio
async def test_auth_failure_retains_last_good_and_requires_repair(monkeypatch) -> None:
    snapshot = load_fixture("powered-doorbell.json")
    transport = DeterministicTransport([snapshot], failures=[ReolinkSetupError("invalid_auth")])
    calls = 0

    async def connect(**_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return DeterministicTransport([snapshot])
        return transport

    monkeypatch.setattr(state.runtime_data, "client_connector", connect)
    await state.apply_config(DeviceConfig(id="repair", host="192.168.1.25", username="u", password="p"))
    try:
        await state._discard_client("repair")
        entry = state.registry.get("repair")
        result = await state.refresh_entry(entry)
        assert result["stale"] is True
        assert entry["availability"] == "reauth_required"
        assert len(entry["channels"]) == 1
    finally:
        await state.remove_config("repair")
