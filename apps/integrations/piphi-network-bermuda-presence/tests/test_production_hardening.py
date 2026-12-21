from __future__ import annotations

import asyncio
import json
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from piphi_network_bermuda_presence.coordinator import PresenceCoordinator, entity_id
from piphi_network_bermuda_presence.gateway import GatewayError, Observation
from piphi_network_bermuda_presence.inference import PresenceEngine, Receiver
from piphi_network_bermuda_presence.main import app
from piphi_network_bermuda_presence.persistence import load_state, save_state
from piphi_network_bermuda_presence.privacy import redact
from piphi_network_bermuda_presence.schemas import DeviceConfig

ROOT = Path(__file__).parents[1]
FIXTURE = json.loads((ROOT / "tests/fixtures/ha-bermuda-iqs-fixtures.json").read_text())
T0 = datetime(2026, 11, 29, tzinfo=UTC)


def _observation(sequence: int, rssi: int, *, handle: str = "ble_11111111111111111111111111111111") -> Observation:
    return Observation(
        sequence, handle, "rx-a", "proxy", sequence * 1000, T0 + timedelta(seconds=sequence),
        False, rssi, -59, False, "random", ("fcd2",), {}, {"fcd2": bytes.fromhex(FIXTURE["bthome_v2"]["service_data"])},
    )


def test_fixture_provenance_and_rotating_addresses_keep_one_opaque_identity() -> None:
    assert FIXTURE["provenance"]["limitations"].startswith("No physical gateway")
    handle = FIXTURE["private_address_rotation"]["opaque_handle"]
    assert len(FIXTURE["private_address_rotation"]["addresses"]) == 2
    assert entity_id("cfg", handle) == entity_id("cfg", handle)
    assert all(address not in entity_id("cfg", handle) for address in FIXTURE["private_address_rotation"]["addresses"])


@given(st.lists(st.integers(min_value=-120, max_value=20), min_size=1, max_size=80))
def test_property_inference_is_bounded_and_never_invents_unconfigured_devices(rssis: list[int]) -> None:
    engine = PresenceEngine([FIXTURE["private_address_rotation"]["opaque_handle"]], smoothing_samples=8)
    engine.set_topology(7, [Receiver("rx-a", "area-a", "Fixture A", radius_m=100)])
    for sequence, rssi in enumerate(rssis, start=1):
        engine.ingest(_observation(sequence, rssi), now=T0 + timedelta(seconds=sequence))
    assert set(engine.devices) == {FIXTURE["private_address_rotation"]["opaque_handle"]}
    pair = next(iter(engine.devices.values())).pairs.get("rx-a")
    assert pair is None or len(pair.rssi_history) <= 8
    assert engine.devices[FIXTURE["private_address_rotation"]["opaque_handle"]].presence in {"unknown", "home", "away"}


def test_recursive_privacy_redaction_removes_macs_credentials_payloads_and_history() -> None:
    value = {
        "nested": [{"gateway_token": "canary", "peer": "7A:11:22:33:44:55"}],
        "service_data": {"fcd2": b"packet"},
        "room_history": ["area-a", "area-b"],
        "safe": "kept",
    }
    rendered = json.dumps(redact(value))
    for private in ("canary", "7A:11:22:33:44:55", "packet", "area-a", "area-b"):
        assert private not in rendered
    assert redact(value)["safe"] == "kept"


def test_persistence_is_owner_only_atomic_and_excludes_rooms_handles_and_credentials(tmp_path: Path) -> None:
    path = tmp_path / "private/state.json"
    save_state({"cfg": {"devices": {"cfg:ble:opaque": {
        "last_good_presence": "home", "last_seen_at": T0.isoformat(),
        "area_id": "secret-room", "api_token": "canary",
    }}}}, path)
    content = path.read_text()
    assert "secret-room" not in content and "canary" not in content
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert load_state(path)["cfg"]["devices"]["cfg:ble:opaque"]["last_good_presence"] == "home"


@pytest.mark.anyio
async def test_only_health_is_public_and_runtime_auth_fails_closed(monkeypatch) -> None:
    from piphi_network_bermuda_presence import state

    state.runtime.auth.update(container_id="", internal_token="")
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://runtime") as client:
        assert (await client.get("/health")).status_code == 200
        for path in ("/diagnostics", "/entities", "/state", "/events", "/openapi.json", "/docs"):
            assert (await client.get(path)).status_code in {401, 503}


def test_container_and_release_contract_are_non_root_read_only_compatible() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    for required in (
        "USER piphi", 'VOLUME ["/var/lib/piphi/bermuda-presence"]', "HEALTHCHECK",
        'org.opencontainers.image.version="${RELEASE_VERSION}"',
        'io.piphi.manifest.sha256="${MANIFEST_SHA256}"',
        'io.piphi.behaviors.sha256="${BEHAVIORS_SHA256}"',
    ):
        assert required in dockerfile


def test_malformed_gateway_values_fail_without_payload_echo() -> None:
    raw = {
        "schema_version": "piphi.ble.observation.v1", "sequence": True,
        "device_handle": "ble_11111111111111111111111111111111", "receiver_id": "rx-a",
        "observed_monotonic_ms": 1, "ingested_at": T0.isoformat(), "rssi": -40,
    }
    with pytest.raises(GatewayError, match="invalid sequence") as caught:
        Observation.from_payload(raw)
    assert "device_handle" not in str(caught.value)


def test_restart_restores_last_good_without_restoring_room_history() -> None:
    handle = FIXTURE["private_address_rotation"]["opaque_handle"]
    first = PresenceEngine([handle])
    first.set_topology(7, [Receiver("rx-a", "area-a", "Fixture A", radius_m=100)])
    first.ingest(_observation(1, -45), now=T0 + timedelta(seconds=1))
    record = {
        entity_id("cfg", handle): {
            "last_good_presence": first.devices[handle].last_good_presence,
            "last_seen_at": first.devices[handle].last_seen_at.isoformat(),
        }
    }
    restored = PresenceEngine([handle])
    restored.restore_last_good(record, lambda value: entity_id("cfg", value))
    assert restored.devices[handle].last_good_presence == "home"
    assert restored.devices[handle].presence == "unknown"
    assert restored.devices[handle].area_id is None


@pytest.mark.anyio
async def test_refresh_backpressure_coalesces_to_one_bounded_task() -> None:
    config = DeviceConfig.model_validate({
        "id": "bounded", "gateway_url": "https://gateway.test", "api_token": "test-consumer-capability",
        "consumer_id": "bounded", "selected_device_handles": [FIXTURE["private_address_rotation"]["opaque_handle"]],
    })
    coordinator = PresenceCoordinator(config, lambda *_args: None)
    release = asyncio.Event()

    async def blocked_refresh() -> None:
        await release.wait()

    coordinator.refresh_once = blocked_refresh  # type: ignore[method-assign]
    assert coordinator.request_refresh() is True
    assert coordinator.request_refresh() is False
    assert coordinator._refresh_task is not None
    release.set()
    await coordinator._refresh_task
    assert coordinator.request_refresh() is True
    await asyncio.sleep(0)
    release.set()
    await coordinator.stop(unregister=False)
