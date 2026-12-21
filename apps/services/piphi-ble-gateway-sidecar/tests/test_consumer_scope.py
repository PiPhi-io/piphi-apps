import hashlib
import json
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from piphi_ble_gateway_sidecar.ble_models import Advertisement, Matcher
from piphi_ble_gateway_sidecar.gateway import Gateway
from piphi_ble_gateway_sidecar.main import app
from piphi_ble_gateway_sidecar.scanner import NoopCapabilityAdapter

pytestmark = pytest.mark.anyio
TOKEN = "synthetic-test-token"
DIGEST = hashlib.sha256(TOKEN.encode()).hexdigest()
ENV = "PIPHI_BLE_CONSUMER_TOKEN_SHA256"
HANDLE = "ble_" + "1" * 32
OTHER = "ble_" + "2" * 32


@pytest.mark.parametrize("grant,matcher,mode", [
    (DIGEST, {"device_handles": [HANDLE]}, "passive"),
    ({}, {"device_handles": [HANDLE]}, "passive"),
    ({"device_handles": []}, {"device_handles": [HANDLE]}, "passive"),
    ({"device_handles": [HANDLE]}, {"manufacturer_ids": [76]}, "passive"),
    ({"device_handles": [HANDLE]}, {"service_uuids": ["180f"]}, "passive"),
    ({"device_handles": [HANDLE]}, {"device_handles": [HANDLE, OTHER]}, "passive"),
    ({"device_handles": [HANDLE]}, {"device_handles": [OTHER]}, "passive"),
    ({"device_handles": [HANDLE]}, {"device_handles": [HANDLE]}, "auto"),
    ({"device_handles": [HANDLE]}, {"device_handles": [HANDLE]}, "active"),
    ({"device_handles": [HANDLE], "allow_active": "true"}, {"device_handles": [HANDLE]}, "active"),
])
async def test_registration_cannot_expand_authority(monkeypatch, grant, matcher, mode):
    if isinstance(grant, dict):
        grant = {"token_sha256": DIGEST, **grant}
    monkeypatch.setenv(ENV, json.dumps({"sensor": grant}))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.put("/v1/ble/consumers/sensor", headers={"Authorization": f"Bearer {TOKEN}"},
                                    json={"matcher": matcher, "scan_mode": mode})
    assert response.status_code == 403


@pytest.fixture
def radio(tmp_path):
    scanner = AsyncMock(adapter="test", receiver_kind="local", backend="fake")
    return Gateway(scanner, NoopCapabilityAdapter(), secret_path=tmp_path / "key",
                   checkpoint_path=tmp_path / "checkpoint")


async def test_narrowing_discards_samples_and_ambient_frames_never_persist(radio, monkeypatch):
    await radio.start()
    a, b = radio._handle("a"), radio._handle("b")
    monkeypatch.setenv(ENV, json.dumps({"sensor": {"token_sha256": DIGEST, "device_handles": [a, b]}}))
    old = await radio.register("sensor", TOKEN, Matcher(frozenset([a, b])), "passive", 10)
    for address in ("a", "b", "ambient"):
        await radio.ingest(Advertisement(address, 1000, -42, service_data={"180f": address.encode()}))
    assert len(old.queue) == 2
    persisted = radio.checkpoint_path.read_text()
    assert radio._handle("ambient") not in persisted and b"ambient".hex() not in persisted
    new = await radio.register("sensor", TOKEN, Matcher(frozenset([a])), "passive", 10)
    assert not new.queue and not new.latest and not old.queue and not old.latest
    await radio.unregister("sensor", TOKEN)
    again = await radio.register("sensor", TOKEN, Matcher(frozenset([a])), "passive", 10)
    assert not again.queue


@pytest.mark.parametrize("stage", ["diagnostics", "recover", "stop", "start"])
async def test_revocation_during_recovery_stops_plan(radio, monkeypatch, stage):
    await radio.start()
    monkeypatch.setenv(ENV, json.dumps({"sensor": {"token_sha256": DIGEST, "device_handles": [HANDLE]}}))
    await radio.register("sensor", TOKEN, Matcher(frozenset([HANDLE])), "passive", 4)
    radio.scanner_state = "failed"
    radio.scanner.start.reset_mock()
    adapter = radio.capability_adapter

    async def revoke(*args):
        monkeypatch.delenv(ENV)
        return {} if stage == "diagnostics" else True

    monkeypatch.setattr(adapter, "recover", AsyncMock(return_value=True))
    target = adapter if stage in ("diagnostics", "recover") else radio.scanner
    monkeypatch.setattr(target, stage, AsyncMock(side_effect=revoke))
    assert not await radio.supervise_once()
    if stage == "diagnostics":
        adapter.recover.assert_not_awaited()
    if stage != "start":
        radio.scanner.start.assert_not_awaited()
    assert not radio.consumers and radio.scanner_state == "stopped"


async def test_checkpoint_failure_cannot_keep_revoked_scanner_running(radio, monkeypatch):
    await radio.start()
    handle = radio._handle("a")
    monkeypatch.setenv(ENV, json.dumps({"sensor": {"token_sha256": DIGEST, "device_handles": [handle]}}))
    consumer = await radio.register("sensor", TOKEN, Matcher(frozenset([handle])), "passive", 4)
    await radio.ingest(Advertisement("a", 1000, -42))
    assert consumer.queue and radio._checkpoint
    monkeypatch.setattr(radio, "_save_checkpoint", Mock(side_effect=OSError("synthetic read-only volume")))
    monkeypatch.delenv(ENV)
    assert not await radio.supervise_once()
    radio.scanner.stop.assert_awaited_once()
    assert not consumer.queue and not radio.consumers and not radio._checkpoint
    assert not radio.service_available


async def test_runtime_revocation_while_probing_blocks_recovery(radio, monkeypatch):
    await radio.start()
    monkeypatch.setenv(ENV, json.dumps({"sensor": {"token_sha256": DIGEST, "device_handles": [HANDLE]}}))
    await radio.register("sensor", TOKEN, Matcher(frozenset([HANDLE])), "passive", 4)
    radio.scanner_state = "failed"

    async def revoke():
        monkeypatch.delenv("PIPHI_CONTAINER_ID")
        return {}

    monkeypatch.setattr(radio.capability_adapter, "diagnostics", revoke)
    monkeypatch.setattr(radio.capability_adapter, "recover", AsyncMock(return_value=True))
    assert not await radio.supervise_once()
    radio.capability_adapter.recover.assert_not_awaited()
    assert not radio.consumers and radio.scanner_state == "stopped"
