from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
import asyncio
import platform
from typing import Protocol
from uuid import UUID

from .ble_models import BLUETOOTH_BASE_SUFFIX, Advertisement, Matcher, ScanMode

DetectionCallback = Callable[[Advertisement], Awaitable[None]]
BlueZPattern = tuple[int, int, bytes]
# (offset within AD payload, AD type, exact prefix). An opaque handle is
# not an over-the-air address. Handle-only presence supports these beacons.
BEACON_PATTERNS = (
    (0, 0x16, b"\xd2\xfc"),          # BTHome service data, UUID 0xfcd2
    (0, 0x16, b"\xaa\xfe"),          # Eddystone service data
    (0, 0xff, b"\x4c\x00\x02\x15"),  # Apple iBeacon
)
MAX_BLUEZ_PATTERNS = 32


def passive_patterns(matchers: Iterable[Matcher]) -> tuple[BlueZPattern, ...]:
    patterns: set[BlueZPattern] = set()
    for matcher in matchers:
        if matcher.manufacturer_ids:
            # Manufacturer and UUID filters are conjunctive. A company
            # prefix suffices here; the gateway checks all categories.
            patterns.update((0, 0xff, company.to_bytes(2, "little")) for company in matcher.manufacturer_ids)
        elif matcher.service_uuids:
            for value in matcher.service_uuids:
                raw = UUID(value).bytes
                if value.endswith(BLUETOOTH_BASE_SUFFIX):
                    raw = raw[:4]
                if len(raw) == 4 and raw[:2] == b"\0\0":
                    raw = raw[2:]
                # Service Data and incomplete/complete Service UUID lists.
                for ad_type in {2: (0x16, 2, 3), 4: (0x20, 4, 5), 16: (0x21, 6, 7)}[len(raw)]:
                    patterns.add((0, ad_type, raw[::-1]))
        else:
            patterns.update(BEACON_PATTERNS)
        if len(patterns) > MAX_BLUEZ_PATTERNS:
            raise ValueError("passive BlueZ pattern capacity exceeded")
    return tuple(sorted(patterns))


class Scanner(Protocol):
    backend: str
    adapter: str
    receiver_kind: str

    async def start(self, mode: ScanMode, callback: DetectionCallback) -> None: ...
    async def stop(self) -> None: ...


class BleakCallbackScanner:
    """Continuous Bleak callback scanner (BlueZ on Linux, WinRT on Windows)."""

    def __init__(self, adapter: str | None = None, *, callback_capacity: int = 256) -> None:
        self.adapter = adapter or "default"
        system = platform.system().lower()
        self.backend = "bleak-winrt" if system == "windows" else "bleak-bluez" if system == "linux" else "bleak"
        self.receiver_kind = "local"
        self._scanner = None
        self.passive_patterns = BEACON_PATTERNS
        self._generation = 0
        self._tasks: set[asyncio.Task] = set()
        self.callback_capacity = max(1, min(callback_capacity, 4096))
        self.callback_drops = 0

    async def start(self, mode: ScanMode, callback: DetectionCallback) -> None:
        from bleak import BleakScanner

        self._generation += 1
        generation = self._generation

        async def deliver(advert: Advertisement) -> None:
            if generation == self._generation:
                await callback(advert)

        def detected(device, advertisement_data) -> None:
            if generation != self._generation:
                return
            if len(self._tasks) >= self.callback_capacity:
                self.callback_drops += 1
                return
            details = getattr(device, "details", None)
            address_type = "unknown"
            if isinstance(details, dict):
                address_type = str(details.get("AddressType") or details.get("address_type") or "unknown")
            advert = Advertisement(
                address=str(device.address),
                observed_monotonic_ms=__import__("time").monotonic_ns() // 1_000_000,
                rssi=int(getattr(advertisement_data, "rssi", -127)),
                tx_power=getattr(advertisement_data, "tx_power", None),
                connectable=bool(getattr(advertisement_data, "connectable", False)),
                address_type=address_type,
                service_uuids=tuple(advertisement_data.service_uuids or ()),
                manufacturer_data=dict(advertisement_data.manufacturer_data or {}),
                service_data=dict(advertisement_data.service_data or {}),
            )
            task = asyncio.create_task(deliver(advert))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

        kwargs = {"scanning_mode": "passive" if mode == "passive" else "active"}
        if mode == "passive" and self.backend == "bleak-bluez":
            kwargs["bluez"] = {"or_patterns": list(self.passive_patterns)}
        if self.adapter != "default":
            kwargs["adapter"] = self.adapter
        try:
            self._scanner = BleakScanner(detection_callback=detected, **kwargs)
            await self._scanner.start()
        except (Exception, asyncio.CancelledError):
            await self.stop()
            raise

    async def stop(self) -> None:
        self._generation += 1
        scanner, self._scanner = self._scanner, None
        tasks, self._tasks = self._tasks, set()
        for task in tasks:
            task.cancel()
        if scanner is not None:
            try:
                await scanner.stop()
            except Exception:
                # A backend can fail before its watcher is fully initialized.
                # Cleanup must remain idempotent so a later registration can retry.
                pass
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


class CapabilityAdapter(Protocol):
    async def diagnostics(self) -> dict: ...
    async def recover(self) -> bool: ...


class NoopCapabilityAdapter:
    async def diagnostics(self) -> dict:
        return {"supported": False, "available": False}

    async def recover(self) -> bool:
        # No adapter control is required for a scanner-only retry.
        return True
