import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from piphi_ble_gateway_sidecar.ble_models import Advertisement, Matcher
from piphi_ble_gateway_sidecar.gateway import Gateway, gateway
from piphi_ble_gateway_sidecar.main import app
from piphi_ble_gateway_sidecar.scanner import BleakCallbackScanner, NoopCapabilityAdapter, passive_patterns

pytestmark = pytest.mark.anyio
TOKEN = "passive-test-token"


@pytest.fixture
async def radio(tmp_path, provision_consumers):
    scanner = AsyncMock(adapter="test", receiver_kind="local", backend="fake")
    radio = Gateway(scanner, NoopCapabilityAdapter(), secret_path=tmp_path / "key",
                    checkpoint_path=tmp_path / "checkpoint")
    await radio.start()
    handle = radio._handle("test")
    provision_consumers(handle, allow_active=True, passive=TOKEN, active="a" * 16)
    return radio, Matcher(frozenset({handle}))


async def test_bluez_passive_patterns_and_callback_invalidation(monkeypatch):
    callbacks, received = [], []
    event = SimpleNamespace(service_data={}, manufacturer_data={}, service_uuids=[])
    device = SimpleNamespace(address="test")

    class Backend:
        def __init__(self, detection_callback, **kwargs):
            assert kwargs["scanning_mode"] == "passive" and kwargs["adapter"] == "hci3"
            patterns = kwargs["bluez"]["or_patterns"]
            assert (0, 0x16, b"\xd2\xfc") in patterns
            assert 0 < len(patterns) <= 32 and all(prefix for _, _, prefix in patterns)
            callbacks.append(detection_callback)

        async def start(self):
            pass

        async def stop(self):
            callbacks[-1](device, event)
            await asyncio.sleep(0)

    async def receive(advert):
        received.append(advert)

    monkeypatch.setitem(sys.modules, "bleak", SimpleNamespace(BleakScanner=Backend))
    monkeypatch.setattr("piphi_ble_gateway_sidecar.scanner.platform.system", lambda: "Linux")
    scanner = BleakCallbackScanner("hci3")
    await scanner.start("passive", receive)
    callbacks[0](device, event)
    await scanner.stop()
    await scanner.start("passive", receive)
    callbacks[0](device, event)
    callbacks[1](device, event)
    await asyncio.sleep(0)
    await scanner.stop()
    assert len(received) == 1


async def test_failed_put_is_unavailable_and_retryable(provision_consumers, monkeypatch):
    handle = gateway._handle("test")
    provision_consumers(handle, passive=TOKEN)
    start = AsyncMock(side_effect=[OSError("private backend failure"), None])
    monkeypatch.setattr(gateway.scanner, "start", start)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                 headers={"Authorization": f"Bearer {TOKEN}"}) as client:
        path = "/v1/ble/consumers/passive"
        body = {"matcher": {"device_handles": [handle]}}
        failed = await client.put(path, json=body)
        assert failed.status_code == 503 and "private" not in failed.text
        assert not gateway.consumers and not gateway.receiver_healthy
        assert (await client.get("/v1/ble/snapshot/passive")).status_code == 403
        assert (await client.put(path, json=body)).status_code == 200
        assert [call.args[0] for call in start.await_args_list] == ["passive", "passive"]


async def test_revoked_escalation_reconciles_survivor_and_drops_old_callbacks(radio, provision_consumers):
    service, matcher = radio
    callbacks = []

    async def starting(mode, callback):
        callbacks.append(callback)
        if mode == "active":
            provision_consumers(*matcher.device_handles, passive=TOKEN)

    service.scanner.start.side_effect = starting
    consumer = await service.register("passive", TOKEN, matcher, "passive", 4)
    with pytest.raises(PermissionError):
        await service.register("active", "a" * 16, matcher, "active", 4)
    assert service.receiver_healthy and service.scan_mode == "passive"
    assert len(callbacks) == 3
    for index, callback in enumerate(callbacks):
        await callback(Advertisement("test", 1000 + index * 2000, -50))
    assert len(consumer.queue) == 1 and consumer.queue[0]["observed_monotonic_ms"] == 5000


async def test_failed_escalation_resumes_passive_consumer(radio):
    service, matcher = radio
    service.scanner.start.side_effect = [None, OSError("unavailable"), None]
    await service.register("passive", TOKEN, matcher, "passive", 4)
    with pytest.raises(RuntimeError):
        await service.register("active", "a" * 16, matcher, "active", 4)
    assert list(service.consumers) == ["passive"]
    assert service.receiver_healthy and service.scan_mode == "passive"


async def test_stopped_plan_retries_without_active_fallback(radio):
    service, matcher = radio
    await service.register("passive", TOKEN, matcher, "passive", 4)
    await service._safe_stop()
    assert await service.supervise_once()
    assert [call.args[0] for call in service.scanner.start.await_args_list] == ["passive", "passive"]


async def test_pending_consumer_is_not_readable_and_failed_mode_change_preserves_old_plan(radio):
    service, matcher = radio

    async def starting(mode, callback):
        if service.scanner.start.await_count <= 2:
            with pytest.raises(PermissionError):
                service.authorize("passive", TOKEN)
        if mode == "active":
            raise OSError("synthetic active scan failure")

    service.scanner.start.side_effect = starting
    await service.register("passive", TOKEN, matcher, "passive", 4)
    await service.ingest(Advertisement("test", 1000, -42))
    with pytest.raises(RuntimeError):
        await service.register("passive", TOKEN, matcher, "active", 4)
    consumer = service.authorize("passive", TOKEN)
    assert consumer.mode == "passive" and service.receiver_healthy
    assert len(consumer.queue) == 1


async def test_passive_plan_compiles_filters_and_restarts_on_change(radio, monkeypatch):
    service, matcher = radio
    starts = []

    class Backend:
        def __init__(self, detection_callback, **kwargs):
            assert kwargs["scanning_mode"] == "passive"
            starts.append(set(kwargs["bluez"]["or_patterns"]))

        async def start(self):
            pass

        async def stop(self):
            pass

    monkeypatch.setitem(sys.modules, "bleak", SimpleNamespace(BleakScanner=Backend))
    monkeypatch.setattr("piphi_ble_gateway_sidecar.scanner.platform.system", lambda: "Linux")
    service.scanner = BleakCallbackScanner()
    bthome = "0000fcd2-0000-1000-8000-00805f9b34fb"
    selected = Matcher(matcher.device_handles, service_uuids=frozenset([bthome]))
    await service.register("passive", TOKEN, selected, "passive", 4)
    assert starts == [{(0, ad_type, b"\xd2\xfc") for ad_type in (0x16, 2, 3)}]
    company = Matcher(matcher.device_handles, manufacturer_ids=frozenset([76]))
    await service.register("active", "a" * 16, company, "passive", 4)
    assert starts[1] == starts[0] | {(0, 0xff, b"\x4c\x00")}
    with pytest.raises(ValueError, match="capacity"):
        excessive = Matcher(matcher.device_handles, manufacturer_ids=frozenset(range(33)))
        await service.register("active", "a" * 16, excessive, "passive", 4)
    assert len(starts) == 2 and service.consumers["active"].matcher == company
    await service.unregister("active", "a" * 16)
    assert starts[2] == starts[0]


async def test_authenticated_cursor_survives_empty_checkpoint(radio):
    service, matcher = radio
    await service.register("passive", TOKEN, matcher, "passive", 4)
    await service.ingest(Advertisement("test", 1000, -42))
    await service.unregister("passive", TOKEN)
    await service.stop()
    restored = Gateway(service.scanner, NoopCapabilityAdapter(), secret_path=service.secret_path,
                       checkpoint_path=service.checkpoint_path)
    await restored.start()
    assert restored.sequence == 1 and not restored._checkpoint


@pytest.mark.parametrize("loss", [
    {"available": False}, {"adapter_powered": False},
    {"rfkill_soft_blocked": True}, {"rfkill_hard_blocked": True},
])
async def test_loss_invalidates_before_backoff_and_failed_restart_stays_unhealthy(radio, loss):
    service, matcher = radio
    status = {"supported": True, "available": True, "adapter_powered": True, "adapter_discovering": False}
    service.capability_adapter.diagnostics = AsyncMock(return_value={**status, **loss})
    await service.register("passive", TOKEN, matcher, "passive", 4)
    service._next_reconnect_at = float("inf")
    assert not await service.supervise_once()
    assert service.scanner_state != "scanning" and not service.receiver_healthy
    service.capability_adapter.diagnostics.return_value = status
    assert not await service.supervise_once()
    assert not service.receiver_healthy
    service._next_reconnect_at = 0
    service.scanner.start.side_effect = [OSError("synthetic failure"), None]
    assert not await service.supervise_once()
    assert not service.receiver_healthy and service.scanner_state == "failed"
    service._next_reconnect_at = 0
    assert await service.supervise_once()
    assert service.receiver_healthy and service.scanner.start.await_count == 3
    assert not await service.supervise_once()
    assert service.receiver_healthy and service.scanner.start.await_count == 3


async def test_diagnostic_loss_cannot_be_erased_by_reappearance(radio):
    service, matcher = radio
    await service.register("passive", TOKEN, matcher, "passive", 4)
    service.capability_adapter.diagnostics = AsyncMock(return_value={"supported": True, "available": False})
    assert not (await service.diagnostics())["receiver_healthy"]
    service.capability_adapter.diagnostics.return_value = {
        "supported": True, "available": True, "adapter_powered": True,
    }
    assert not (await service.diagnostics())["receiver_healthy"]
    assert await service.supervise_once()
    assert service.receiver_healthy and service.scanner.start.await_count == 2


@pytest.mark.parametrize("short,canonical,ad_type,prefix", [
    ("FCD2", "0000fcd2-0000-1000-8000-00805f9b34fb", 0x16, b"\xd2\xfc"),
    ("0000FcD2", "0000fcd2-0000-1000-8000-00805f9b34fb", 0x16, b"\xd2\xfc"),
    ("1234ABCD", "1234abcd-0000-1000-8000-00805f9b34fb", 0x20, b"\xcd\xab\x34\x12"),
])
async def test_uuid_aliases_share_patterns_live_matching_and_replay(radio, short, canonical, ad_type, prefix):
    service, matcher = radio
    abbreviated = Matcher(matcher.device_handles, service_uuids=frozenset([short]))
    full = Matcher(matcher.device_handles, service_uuids=frozenset([canonical]))
    assert passive_patterns([abbreviated]) == passive_patterns([full])
    assert (0, ad_type, prefix) in passive_patterns([abbreviated])
    consumer = await service.register("passive", TOKEN, abbreviated, "passive", 4)
    await service.ingest(Advertisement("test", 1000, -40, service_data={canonical: b"\x40"}))
    await service.ingest(Advertisement("test", 3000, -42, service_uuids=(short,)))
    await service.ingest(Advertisement("test", 5000, -50, service_data={short: b"\x40"}))
    assert len(consumer.queue) == 3
    assert consumer.queue[1]["service_uuids"] == [canonical]
    assert consumer.queue[2]["service_data"] == {canonical: "40"}
    await service.stop()
    await service.start()
    restored = await service.register("passive", TOKEN, full, "passive", 4)
    assert len(restored.queue) == 1 and restored.queue[0]["replayed"]
    assert restored.queue[0]["service_data"] == {canonical: "40"}


@pytest.mark.parametrize("field", ["owner", "device_handle", "sequence", "ingested_at", "sealed",
                                   "cursor", "saved_at_ms"])
async def test_checkpoint_metadata_must_authenticate_before_cursor_or_replay(radio, field):
    service, matcher = radio
    await service.register("passive", TOKEN, matcher, "passive", 4)
    await service.ingest(Advertisement("test", 1000, -50))
    await service.stop()
    data = json.loads(service.checkpoint_path.read_text())
    target = data if field in {"cursor", "saved_at_ms"} else data["observations"][0]
    target[field] = 2**60 if field in {"sequence", "cursor", "saved_at_ms"} else "00"
    service.checkpoint_path.write_text(json.dumps(data))
    restored = Gateway(service.scanner, NoopCapabilityAdapter(), secret_path=service.secret_path,
                       checkpoint_path=service.checkpoint_path)
    await restored.start()
    assert not restored._checkpoint and restored.sequence == 0
    consumer = await restored.register("passive", TOKEN, matcher, "passive", 4)
    assert not consumer.queue
