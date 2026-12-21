from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import tempfile
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from datetime import UTC, datetime
from time import monotonic_ns, time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .ble_models import SCHEMA_VERSION, Advertisement, Matcher, ScanMode, bounded_hex_map, service_uuid, utc_now
from .consumer_auth import allowed
from .scanner import BleakCallbackScanner, BlueZPattern, CapabilityAdapter, Scanner, passive_patterns
from .bluez import default_capability_adapter
from .bthome_crypto import BTHOME_UUIDS, BTHomeDecryptionError, decrypt_bthome

DEFAULT_CAPACITY = 128
MAX_CAPACITY = 1024
MAX_REPLAY_LIMIT = 500
MAX_CHECKPOINT_ITEMS = 256
CHECKPOINT_MAX_AGE_MS = 300_000
DEDUP_WINDOW_MS = 1_000


class ScannerUnavailable(RuntimeError):
    """A registration could not obtain a running scanner."""


@dataclass(slots=True)
class Consumer:
    consumer_id: str
    token_digest: str
    matcher: Matcher
    mode: ScanMode
    capacity: int
    bind_keys: dict[str, bytes] = field(default_factory=dict, repr=False)
    queue: deque[dict] = field(default_factory=deque)
    latest: dict[str, dict] = field(default_factory=dict)
    high_water: int = 0
    dropped: int = 0
    coalesced: int = 0
    lost_through: int = 0
    decrypt_failures: int = 0
    registered: bool = False

    def permitted(self) -> bool:
        return allowed(self.consumer_id, self.token_digest, self.matcher, self.mode)

    def clear(self) -> None:
        self.registered = False
        self.queue.clear()
        self.latest.clear()
        self.bind_keys.clear()


class Gateway:
    def __init__(
        self,
        scanner: Scanner | None = None,
        capability_adapter: CapabilityAdapter | None = None,
        *,
        receiver_id: str | None = None,
        secret_path: str | Path | None = None,
        checkpoint_path: str | Path | None = None,
    ) -> None:
        self.scanner = scanner or BleakCallbackScanner(os.getenv("PIPHI_BLE_ADAPTER"))
        self.capability_adapter = capability_adapter or default_capability_adapter(self.scanner.adapter)
        self.receiver_id = receiver_id or os.getenv("PIPHI_BLE_RECEIVER_ID", "")
        self.secret_path = Path(secret_path or os.getenv("PIPHI_BLE_HANDLE_KEY_PATH", "/var/lib/piphi/ble-gateway/ble-handle.key"))
        self.checkpoint_path = Path(checkpoint_path or os.getenv("PIPHI_BLE_CHECKPOINT_PATH", "/var/lib/piphi/ble-gateway/ble-latest.json"))
        self.consumers: dict[str, Consumer] = {}
        self.scanner_state = "stopped"
        self.service_available = False
        self.receiver_healthy = False
        self.scan_mode: ScanMode | None = None
        self._patterns: tuple[BlueZPattern, ...] = ()
        self._scan_generation = 0
        self.sequence = 0
        self.reconnects = 0
        self.observations_received = 0
        self.observations_deduplicated = 0
        self._last_observation_ms: int | None = None
        self._secret: bytes | None = None
        self._dedup: dict[str, tuple[int, bytes]] = {}
        self._checkpoint: list[dict] = []
        self._lock = asyncio.Lock()
        self._ingest_lock = asyncio.Lock()
        self._next_reconnect_at = 0.0
        self._reconnect_delay = 1.0

    async def start(self) -> None:
        self._load_secret()
        if not self.receiver_id:
            self.receiver_id = f"gw_{hmac.new(self._secret or b'', b'receiver', hashlib.sha256).hexdigest()[:24]}"
        if re.fullmatch(r"gw_[0-9a-f]{24}", self.receiver_id) is None:
            raise ValueError("PIPHI_BLE_RECEIVER_ID must be an opaque gw_ identity")
        self._load_checkpoint()
        self.service_available = True
        await self._apply_plan()

    async def stop(self) -> None:
        self.service_available = False
        async with self._lock:
            if self.scanner_state in {"scanning", "starting", "failed"}:
                await self._safe_stop()
            self.scanner_state = "stopped"
            self.receiver_healthy = False
            for consumer in self.consumers.values():
                consumer.clear()
            self.consumers.clear()
            self._save_checkpoint()

    def authorize(self, consumer_id: str, token: str, *, removing: bool = False) -> Consumer:
        consumer = self.consumers.get(consumer_id)
        if (not self.service_available or consumer is None
                or (not removing and not consumer.registered)
                or not hmac.compare_digest(consumer.token_digest, self._token_digest(token))
                or not consumer.permitted()):
            raise PermissionError("consumer authorization failed")
        return consumer

    async def register(
        self, consumer_id: str, token: str, matcher: Matcher, mode: ScanMode, capacity: int,
        bind_keys: dict[str, bytes] | None = None,
    ) -> Consumer:
        if not matcher.bounded:
            raise ValueError("at least one bounded matcher scope is required")
        if not 1 <= capacity <= MAX_CAPACITY:
            raise ValueError(f"queue_capacity must be between 1 and {MAX_CAPACITY}")
        existing = self.consumers.get(consumer_id)
        if existing and not hmac.compare_digest(existing.token_digest, self._token_digest(token)):
            raise PermissionError("consumer authorization failed")
        keys = dict(bind_keys or {})
        if set(keys) - set(matcher.device_handles) or any(len(key) != 16 for key in keys.values()):
            raise ValueError("bind keys must be scoped to matched opaque device handles")
        consumer = Consumer(consumer_id, self._token_digest(token), matcher, mode, capacity, keys)
        if not self.service_available or not consumer.permitted():
            raise PermissionError("consumer authorization failed")
        if self.scanner.backend == "bleak-bluez" and mode == "passive":
            # Validate even while another consumer requests active mode:
            # passive operation must still fit when that consumer leaves.
            self._passive_patterns(consumer)
        prior = None
        if existing and existing.matcher == matcher and existing.bind_keys == keys:
            if existing.registered:
                prior = existing
            consumer.queue = deque(list(existing.queue)[-capacity:])
            consumer.latest = existing.latest.copy()
            consumer.high_water = min(existing.high_water, capacity)
            consumer.dropped = existing.dropped
            consumer.coalesced = existing.coalesced
            consumer.lost_through = existing.lost_through
            consumer.decrypt_failures = existing.decrypt_failures
        elif existing:
            self._forget(existing)
            if not self.service_available:
                await self._apply_plan()
                raise PermissionError("consumer authorization failed")
        else:
            self._replay_checkpoint(consumer)
        self.consumers[consumer_id] = consumer
        try:
            await self._apply_plan()
            if self.consumers.get(consumer_id) is not consumer or not consumer.permitted():
                raise PermissionError("consumer authorization failed")
            if self.scanner_state != "scanning" or not self.receiver_healthy:
                raise ScannerUnavailable("BLE scanner unavailable")
        except (Exception, asyncio.CancelledError):
            consumer.clear()
            if self.consumers.get(consumer_id) is consumer:
                self.consumers.pop(consumer_id)
                # Only roll back a mode/capacity change, never a changed
                # matcher or bind key, and never resurrect a revoked grant.
                if prior and prior.permitted() and self.service_available:
                    self.consumers[consumer_id] = prior
                await self._apply_plan()
            raise
        consumer.registered = True
        if existing:
            existing.clear()
        return consumer

    async def unregister(self, consumer_id: str, token: str) -> None:
        self._forget(self.authorize(consumer_id, token, removing=True))
        await self._apply_plan()

    def _forget(self, consumer: Consumer) -> None:
        self.consumers.pop(consumer.consumer_id, None)
        consumer.clear()
        if not self._checkpoint:
            return
        owner = self._owner(consumer)
        remaining = [row for row in self._checkpoint if row["owner"] != owner]
        if len(remaining) != len(self._checkpoint):
            self._checkpoint = remaining
            try:
                self._save_checkpoint()
            except OSError:
                # Failed eviction must not interrupt the pending scanner stop.
                self.service_available = False
                for other in self.consumers.values():
                    other.clear()
                self.consumers.clear()
                self._checkpoint.clear()

    def _prune(self) -> bool:
        revoked = [c for c in self.consumers.values() if not c.permitted()]
        for consumer in revoked:
            self._forget(consumer)
        return bool(revoked)

    def plan(self) -> ScanMode | None:
        modes = {consumer.mode for consumer in self.consumers.values()}
        if "active" in modes:
            return "active"
        if "auto" in modes:
            return "auto"
        if "passive" in modes:
            return "passive"
        return None

    def _passive_patterns(self, candidate: Consumer | None = None) -> tuple[BlueZPattern, ...]:
        consumers = self.consumers.copy()
        if candidate is not None:
            consumers[candidate.consumer_id] = candidate
        return passive_patterns(c.matcher for c in consumers.values() if c.mode == "passive")

    def _target(self) -> tuple[ScanMode | None, tuple[BlueZPattern, ...]]:
        self._prune()
        mode = self.plan() if self.service_available else None
        if mode == "passive" and self.scanner.backend == "bleak-bluez":
            return mode, self._passive_patterns()
        return mode, ()

    def _callback(self, generation: int):
        async def receive(advert: Advertisement) -> None:
            if generation == self._scan_generation and self.scanner_state == "scanning":
                await self.ingest(advert, generation=generation)
        return receive

    async def _apply_plan(self) -> None:
        async with self._lock:
            # Registrations can change during backend I/O. Recompute after
            # every transition, but never spin on a failed stable plan.
            while True:
                desired, patterns = self._target()
                if self.scanner_state != "stopped":
                    if (self.scanner_state == "scanning" and self.receiver_healthy
                            and (desired, patterns) == (self.scan_mode, self._patterns)):
                        return
                    await self._safe_stop()
                    continue
                if desired is None:
                    return
                self.scan_mode, self._patterns = desired, patterns
                if patterns and isinstance(self.scanner, BleakCallbackScanner):
                    self.scanner.passive_patterns = patterns
                self.scanner_state = "starting"
                self._scan_generation += 1
                try:
                    await self.scanner.start(desired, self._callback(self._scan_generation))
                except asyncio.CancelledError:
                    await self._safe_stop()
                    raise
                except Exception:
                    self._scan_generation += 1
                    self.scanner_state = "failed"
                    self.receiver_healthy = False
                else:
                    self.scanner_state = "scanning"
                    self.receiver_healthy = True
                if self._target() == (desired, patterns):
                    return
                await self._safe_stop()

    async def restart(self) -> None:
        self.reconnects += 1
        async with self._lock:
            if self.scanner_state != "stopped":
                await self._safe_stop()
        await self._apply_plan()

    @staticmethod
    def _adapter_lost(status: dict) -> bool:
        return status.get("supported") is True and (
            status.get("available") is False or status.get("adapter_powered") is False
            or status.get("rfkill_soft_blocked") is True or status.get("rfkill_hard_blocked") is True
        )

    async def _adapter_status(self) -> dict:
        generation = self._scan_generation
        status = await self.capability_adapter.diagnostics()
        # A delayed diagnostic must not invalidate a replacement scan. A
        # confirmed loss retires the current callback even during backoff.
        if (generation == self._scan_generation and self.scanner_state == "scanning"
                and self._adapter_lost(status)):
            self._scan_generation += 1
            self.scanner_state = "failed"
            self.receiver_healthy = False
        return status

    async def supervise_once(self) -> bool:
        """Recover only a supported platform adapter whose scan has degraded."""
        if not self.service_available or not self.consumers:
            return False
        if self._prune():
            await self._apply_plan()
            return False
        registrations = tuple(self.consumers.values())

        def still_current() -> bool:
            return (
                self.service_available and len(registrations) == len(self.consumers)
                and all(self.consumers.get(c.consumer_id) is c and c.permitted() for c in registrations)
            )

        diagnostics = await self._adapter_status()
        if self._adapter_lost(diagnostics):
            async with self._lock:
                self._prune()
                if self.scanner_state == "failed":
                    await self._safe_stop()
            return False
        if not still_current():
            await self._apply_plan()
            return False
        platform_degraded = diagnostics.get("supported") is True and (
            diagnostics.get("available") is not True
            # AdvertisementMonitor1 does not require Adapter1.Discovering.
            or (self.scan_mode != "passive" and self.scanner_state == "scanning"
                and diagnostics.get("adapter_discovering") is False)
        )
        if self.scanner_state in {"starting", "stopping"}:
            return False
        if self.scanner_state == "scanning" and self.receiver_healthy and not platform_degraded:
            self._reconnect_delay = 1.0
            return False
        now = __import__("time").monotonic()
        if now < self._next_reconnect_at:
            return False
        available = await self.capability_adapter.recover()
        if not still_current():
            await self._apply_plan()
            return False
        if not available:
            self.receiver_healthy = False
            self._next_reconnect_at = now + self._reconnect_delay
            self._reconnect_delay = min(self._reconnect_delay * 2, 60.0)
            return False
        await self.restart()
        recovered = self.scanner_state == "scanning"
        if recovered:
            self._reconnect_delay = 1.0
            self._next_reconnect_at = 0.0
        else:
            self._next_reconnect_at = now + self._reconnect_delay
            self._reconnect_delay = min(self._reconnect_delay * 2, 60.0)
        return recovered

    async def supervise(self, interval_seconds: float = 5.0) -> None:
        while self.service_available:
            await self.supervise_once()
            await asyncio.sleep(interval_seconds)

    async def _safe_stop(self) -> None:
        self._scan_generation += 1
        self.scanner_state = "stopping"
        self.receiver_healthy = False
        try:
            await self.scanner.stop()
        finally:
            self.scanner_state = "stopped"
            self.scan_mode, self._patterns = None, ()

    async def ingest(self, advert: Advertisement, *, generation: int | None = None) -> None:
        async with self._ingest_lock:
            if generation is not None and generation != self._scan_generation:
                return
            self.observations_received += 1
            now_ms = monotonic_ns() // 1_000_000
            if advert.observed_monotonic_ms > now_ms + 5_000:
                return
            handle = self._handle(advert.address)
            recipients = [
                c for c in self.consumers.values()
                if c.registered and c.matcher.matches(handle, advert) and c.permitted()
            ]
            if not self.service_available or not recipients:
                return
            payload_fingerprint = repr((advert.rssi, advert.tx_power, advert.connectable, advert.address_type,
                sorted(advert.service_uuids), sorted(advert.manufacturer_data.items()), sorted(advert.service_data.items()))).encode()
            previous = self._dedup.get(handle)
            if previous and advert.observed_monotonic_ms <= previous[0]:
                self.observations_deduplicated += 1
                return
            if previous and advert.observed_monotonic_ms - previous[0] <= DEDUP_WINDOW_MS and previous[1] == payload_fingerprint:
                self.observations_deduplicated += 1
                return
            self._dedup[handle] = (advert.observed_monotonic_ms, payload_fingerprint)
            self.sequence += 1
            observation = {
                "schema_version": SCHEMA_VERSION,
                "sequence": self.sequence,
                "device_handle": handle,
                "receiver_id": self.receiver_id,
                "receiver_kind": self.scanner.receiver_kind,
                "observed_monotonic_ms": advert.observed_monotonic_ms,
                "ingested_at": utc_now(),
                "replayed": False,
                "rssi": max(-127, min(20, int(advert.rssi))),
                "connectable": advert.connectable,
                "address_type": advert.address_type if advert.address_type in {"public", "random", "public_identity", "random_identity"} else "unknown",
                "service_uuids": sorted(set(uuid[:64] for uuid in advert.service_uuids))[:64],
                "manufacturer_data": bounded_hex_map(advert.manufacturer_data, numeric_keys=True),
                "service_data": bounded_hex_map(advert.service_data),
            }
            if advert.tx_power is not None:
                observation["tx_power"] = max(-127, min(127, int(advert.tx_power)))
            self._last_observation_ms = now_ms
            for consumer in recipients:
                scoped = dict(observation)
                scoped["service_data"] = dict(observation["service_data"])
                bind_key = consumer.bind_keys.get(handle)
                if bind_key:
                    try:
                        for uuid, payload in advert.service_data.items():
                            if uuid in BTHOME_UUIDS and payload and payload[0] & 0x01:
                                scoped["service_data"][uuid] = decrypt_bthome(
                                    advert.address, payload, bind_key
                                ).hex()
                    except BTHomeDecryptionError:
                        consumer.decrypt_failures += 1
                        continue
                self._enqueue(consumer, scoped)
                # Persist only the original frame, never decrypted service data.
                self._checkpoint_frame(consumer, observation)
            self._save_checkpoint()

    def _enqueue(self, consumer: Consumer, observation: dict) -> None:
        item = dict(observation)
        consumer.latest[item["device_handle"]] = item
        if len(consumer.queue) >= consumer.capacity:
            replacement = next((index for index, old in enumerate(consumer.queue)
                                if old["device_handle"] == item["device_handle"]), None)
            if replacement is not None:
                consumer.lost_through = max(consumer.lost_through, consumer.queue[replacement]["sequence"])
                del consumer.queue[replacement]
                consumer.coalesced += 1
            else:
                dropped = consumer.queue.popleft()
                consumer.lost_through = max(consumer.lost_through, dropped["sequence"])
                consumer.dropped += 1
        consumer.queue.append(item)
        consumer.high_water = max(consumer.high_water, len(consumer.queue))

    def observations(self, consumer: Consumer, after: int, limit: int) -> list[dict]:
        return [item for item in consumer.queue if item["sequence"] > after][:limit]

    def snapshot(self, consumer: Consumer) -> list[dict]:
        return sorted(consumer.latest.values(), key=lambda item: item["sequence"])

    def cursor_gap(self, consumer: Consumer, after: int) -> bool:
        return after < consumer.lost_through

    def _handle(self, address: str) -> str:
        if self._secret is None:
            self._load_secret()
        digest = hmac.new(self._secret or b"", address.strip().lower().encode(), hashlib.sha256).hexdigest()
        return f"ble_{digest[:32]}"

    @staticmethod
    def _token_digest(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def _load_secret(self) -> None:
        self.secret_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.secret_path.parent.chmod(0o700)
        except OSError:
            pass
        if self.secret_path.exists():
            self._secret = self.secret_path.read_bytes()
            if len(self._secret) != 32:
                raise ValueError("BLE handle key must contain exactly 32 bytes")
            try:
                self.secret_path.chmod(0o600)
            except OSError:
                pass
        else:
            self._secret = os.urandom(32)
            descriptor = os.open(self.secret_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(self._secret)
                stream.flush()
                os.fsync(stream.fileno())

    def _owner(self, consumer: Consumer) -> str:
        assert self._secret is not None
        return hmac.digest(self._secret, b"owner:" + consumer.consumer_id.encode(), "sha256").hex()

    def _checkpoint_cipher(self, consumer: Consumer) -> AESGCM:
        assert self._secret is not None
        matcher = consumer.matcher
        scope = json.dumps([
            consumer.consumer_id, consumer.token_digest, sorted(matcher.device_handles),
            sorted(matcher.manufacturer_ids), sorted(matcher.service_uuids),
            sorted((handle, key.hex()) for handle, key in consumer.bind_keys.items()),
        ]).encode()
        return AESGCM(hmac.digest(self._secret, b"checkpoint-v2:" + scope, "sha256"))

    def _checkpoint_frame(self, consumer: Consumer, observation: dict) -> None:
        owner = self._owner(consumer)
        handle = observation["device_handle"]
        nonce = os.urandom(12)
        sealed = self._checkpoint_cipher(consumer).encrypt(nonce, json.dumps(observation).encode(), None)
        self._checkpoint = [row for row in self._checkpoint
                            if (row["owner"], row["device_handle"]) != (owner, handle)]
        self._checkpoint.append({
            "owner": owner, "device_handle": handle, "sequence": observation["sequence"],
            "ingested_at": observation["ingested_at"], "sealed": (nonce + sealed).hex(),
        })
        self._checkpoint = self._checkpoint[-MAX_CHECKPOINT_ITEMS:]

    def _checkpoint_mac(self, payload: dict) -> str:
        assert self._secret is not None
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        return hmac.digest(self._secret, b"checkpoint-index-v1\0" + canonical, "sha256").hex()

    def _load_checkpoint(self) -> None:
        self._checkpoint = []
        try:
            payload = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return
            mac = payload.pop("mac", None)
            if not isinstance(mac, str) or not hmac.compare_digest(mac.encode(), self._checkpoint_mac(payload).encode()):
                return
            if payload["receiver_id"] != self.receiver_id:
                return
            age_ms = int(time() * 1000) - payload["saved_at_ms"]
            if not 0 <= age_ms <= CHECKPOINT_MAX_AGE_MS:
                return
            now = datetime.now(UTC)
            self._checkpoint = [item for item in payload["observations"][-MAX_CHECKPOINT_ITEMS:]
                                if self._checkpoint_item_age_ms(item, now) <= CHECKPOINT_MAX_AGE_MS]
            self.sequence = max(self.sequence, payload["cursor"])
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            self._checkpoint = []

    @staticmethod
    def _checkpoint_item_age_ms(item: dict, now: datetime) -> int:
        try:
            ingested = datetime.fromisoformat(str(item["ingested_at"]).replace("Z", "+00:00"))
            return max(0, int((now - ingested).total_seconds() * 1000))
        except (KeyError, TypeError, ValueError):
            return CHECKPOINT_MAX_AGE_MS + 1

    def _save_checkpoint(self) -> None:
        self.checkpoint_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.checkpoint_path.parent.chmod(0o700)
        except OSError:
            pass
        payload = {"saved_at_ms": int(time() * 1000), "receiver_id": self.receiver_id,
                   "cursor": self.sequence, "observations": self._checkpoint[-MAX_CHECKPOINT_ITEMS:]}
        payload["mac"] = self._checkpoint_mac(payload)
        temporary_name = ""
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.checkpoint_path.parent,
                prefix=f".{self.checkpoint_path.name}.", delete=False,
            ) as temporary:
                temporary_name = temporary.name
                json.dump(payload, temporary, separators=(",", ":"))
                temporary.flush()
                os.fsync(temporary.fileno())
            os.chmod(temporary_name, 0o600)
            os.replace(temporary_name, self.checkpoint_path)
            os.chmod(self.checkpoint_path, 0o600)
        finally:
            if temporary_name:
                try:
                    Path(temporary_name).unlink()
                except FileNotFoundError:
                    pass

    def _replay_checkpoint(self, consumer: Consumer) -> None:
        if not self._checkpoint:
            return
        cipher = self._checkpoint_cipher(consumer)
        owner = self._owner(consumer)
        now = datetime.now(UTC)
        for row in self._checkpoint:
            if row["owner"] != owner:
                continue
            try:
                sealed = bytes.fromhex(row["sealed"])
                item = json.loads(cipher.decrypt(sealed[:12], sealed[12:], None))
            except (ValueError, InvalidTag):
                continue
            if (self._checkpoint_item_age_ms(item, now) <= CHECKPOINT_MAX_AGE_MS
                    and consumer.matcher.matches(item["device_handle"], None, item)):
                item["service_uuids"] = sorted({service_uuid(u) for u in item["service_uuids"]})
                item["service_data"] = {service_uuid(k): v for k, v in item["service_data"].items()}
                item["replayed"] = True
                self._enqueue(consumer, item)

    async def diagnostics(self) -> dict:
        now_ms = monotonic_ns() // 1_000_000
        capability = await self._adapter_status()
        return {
            "service_available": self.service_available,
            "scanner_state": self.scanner_state,
            "scan_mode": self.scan_mode,
            "adapter": self.scanner.adapter,
            "backend": self.scanner.backend,
            "receiver_id": self.receiver_id,
            "receiver_kind": self.scanner.receiver_kind,
            "receiver_healthy": self.receiver_healthy,
            "last_observation_age_ms": None if self._last_observation_ms is None else max(0, now_ms - self._last_observation_ms),
            "reconnects": self.reconnects,
            "observations_received": self.observations_received,
            "observations_deduplicated": self.observations_deduplicated,
            "scanner_callback_drops": int(getattr(self.scanner, "callback_drops", 0)),
            "consumers": {
                key: {"queue_depth": len(value.queue), "queue_capacity": value.capacity,
                      "queue_high_water": value.high_water, "drops": value.dropped,
                      "coalesces": value.coalesced,
                      "decrypt_failures": value.decrypt_failures}
                for key, value in sorted(self.consumers.items())
            },
            "platform_capabilities": capability,
        }


gateway = Gateway()
