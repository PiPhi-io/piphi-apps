from __future__ import annotations

import asyncio
import os
import ssl
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from .mqtt_runtime import REPORT_CLOCKS, matches_identity, parse_source_time
from .settings import DEFAULT_MQTT_BASE_TOPIC, DEFAULT_SIDECAR_BASE_URL
from .zigbee_devices import inventory_current, is_import_eligible, normalize_zigbee2mqtt_device


class SidecarUnavailable(RuntimeError):
    pass


class TopicScopeDenied(SidecarUnavailable):
    pass


class PublicationUnknown(SidecarUnavailable):
    """The sidecar may already have sent this command. Never retry automatically."""

    def __init__(self, message: str, *, published: dict | None = None):
        super().__init__(message)
        self.published = published


class BindingRevoked(RuntimeError):
    pass


def journal_cursor(replay: Any) -> int:
    if (
        not isinstance(replay, dict)
        or type(replay.get("sequence")) is not int
        or replay["sequence"] < 0
        or not isinstance(replay.get("messages"), list)
        or replay.get("ok", True) is not True
        or replay.get("connected", True) is not True
        or replay.get("stale")
        or replay.get("status") in ("disconnected", "offline", "stale", "error")
    ):
        raise SidecarUnavailable("Zigbee2MQTT MQTT journal unavailable")
    return replay["sequence"]


def continuous_replay(
    replay: dict[str, Any], after: int | None, generation: str | None, journal_id: str | None,
) -> bool:
    """A binding can change without resetting the gateway's sequence space."""
    if after is None or replay["sequence"] < after or replay.get("gap") is not None:
        return False
    if journal_id != replay.get("journal_id"):
        return False
    if generation == replay.get("binding_generation"):
        return True
    return all(isinstance(value, str) and value.strip() for value in (
        journal_id, generation, replay.get("binding_generation"),
    ))


def fresh_messages(replay: dict[str, Any], topics: list[str], after: int):
    cursor = journal_cursor(replay)
    if replay.get("gap") is not None or cursor < after:
        raise SidecarUnavailable("Zigbee2MQTT MQTT journal continuity lost")
    for message in replay["messages"]:
        if not isinstance(message, dict) or message.get("topic") not in topics:
            continue
        sequence = message.get("sequence")
        if type(sequence) is not int or not after < sequence <= cursor:
            continue
        after = sequence
        body = message.get("payload")
        if (message.get("retain") or message.get("retained") or
                isinstance(body, dict) and (body.get("retain") or body.get("retained"))):
            continue
        if message.get("stale") or (
            isinstance(body, dict) and (body.get("stale") or body.get("connected") is False)
        ):
            raise SidecarUnavailable("Zigbee2MQTT returned stale state")
        yield message


def device_sidecar_url(saved: str | None) -> str:
    # Discovery runs on Core's network, which can differ from the worker's.
    if os.getenv("PIPHI_RUNTIME_MODE") == "managed":
        return os.getenv("ZIGBEE2MQTT_SIDECAR_URL", "").strip().rstrip("/")
    return str(saved or DEFAULT_SIDECAR_BASE_URL)


class Zigbee2MqttSidecarClient:
    def __init__(
        self,
        base_url: str | None = None,
        timeout_seconds: float = 5.0,
        token: str | None = None,
    ) -> None:
        bound = os.getenv("ZIGBEE2MQTT_SIDECAR_URL", "").strip().rstrip("/")
        self.base_url = (base_url or bound or DEFAULT_SIDECAR_BASE_URL).strip().rstrip("/")
        self.timeout_seconds = timeout_seconds
        grant = os.getenv("PIPHI_ZIGBEE2MQTT_SIDECAR_TOKEN", "").strip()
        worker = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
        managed = os.getenv("PIPHI_RUNTIME_MODE") == "managed" or bool(worker or grant)
        self._bound = bound if managed else self.base_url
        self.token = grant if managed else (token or "").strip()
        self._blocked = managed and (
            not grant or grant == worker or not bound or bound != self.base_url
            or not bound.startswith(("http://", "https://"))
            or any(char in bound for char in "@?#\\")
        )
        self._ssl_context = True if self._blocked else _sidecar_ssl_context(self.base_url)

    def _headers(self) -> dict[str, str]:
        # Check at dispatch so a bad persisted binding cannot break subscriber setup.
        if self._blocked or self.base_url != self._bound:
            raise SidecarUnavailable("Missing or invalid Zigbee2MQTT service binding")
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    async def snapshot(self) -> dict[str, Any]:
        return await self._get_json("/v1/snapshot")

    async def devices(self) -> list[dict[str, Any]]:
        payload = await self._get_json("/v1/devices")
        if isinstance(payload, dict) and not inventory_current(payload):
            return []
        raw_devices = payload.get("devices") if isinstance(payload, dict) else payload
        if not isinstance(raw_devices, list):
            return []
        snapshot = await self._safe_snapshot()
        if not isinstance(snapshot, dict) or not inventory_current(snapshot):
            return []
        base_topic = str(snapshot.get("mqtt_base_topic") or DEFAULT_MQTT_BASE_TOPIC)
        return [
            normalize_zigbee2mqtt_device(
                device,
                default_base_topic=base_topic,
                sidecar_base_url=self.base_url,
            )
            for device in raw_devices
            if isinstance(device, dict) and is_import_eligible(device)
        ]

    async def mqtt_messages(
        self,
        topics: list[str],
        *,
        after_sequence: int = 0,
    ) -> dict[str, Any]:
        payload = await self._post_json(
            "/v1/mqtt/messages",
            {"topics": topics, "after_sequence": after_sequence},
        )
        journal_cursor(payload)
        return payload

    async def mqtt_publish(
        self,
        topic: str,
        payload: dict[str, Any],
        *,
        dry_run: bool = False,
        binding_generation: str | None = None,
    ) -> dict[str, Any]:
        if dry_run:
            return {
                "ok": True,
                "status": "planned",
                "topic": topic,
                "payload": payload,
            }
        body = {"topic": topic, "payload": payload, "dry_run": dry_run}
        if binding_generation is not None:
            body["binding_generation"] = binding_generation
        try:
            result = await self._post_json("/v1/mqtt/publish", body)
        except (SidecarUnavailable, TimeoutError, OSError) as exc:
            raise PublicationUnknown("Zigbee publication outcome unknown") from exc
        if (
            not isinstance(result, dict) or result.get("ok") is not True
            or result.get("status") != "published"
            or result.get("topic", topic) != topic
            or result.get("connected", True) is not True or result.get("stale")
        ):
            raise PublicationUnknown("Zigbee2MQTT sidecar returned an invalid publish response")
        return result

    async def mqtt_publish_confirmed(
        self,
        topic: str,
        payload: dict[str, Any],
        *,
        dry_run: bool = False,
        timeout_seconds: float = 5.0,
        still_active: Callable[[], bool] | None = None,
        expected_ieee: str | None = None,
        expected_endpoint: str | None = None,
    ) -> dict[str, Any]:
        if any(str(value).strip().upper() == "TOGGLE" for value in payload.values()):
            raise ValueError("Zigbee commands require an absolute target")
        if dry_run:
            return await self.mqtt_publish(topic, payload, dry_run=True)
        state_topic = topic.removesuffix("/set")
        before = await self.mqtt_messages([state_topic])
        if still_active is not None and not still_active():
            raise BindingRevoked
        baseline = journal_cursor(before)
        generation = before.get("binding_generation")
        if not isinstance(generation, str) or not generation.strip():
            raise SidecarUnavailable("Missing MQTT binding generation")
        receipt = None
        try:
            started = datetime.now(UTC)
            published = await self.mqtt_publish(topic, payload, binding_generation=generation)
            cursor = published.get("published_sequence")
            if (
                published.get("ok") is not True or published.get("status") != "published"
                or published.get("binding_generation") != generation
                or published.get("topic") != topic or published.get("payload") != payload
                or type(cursor) is not int or cursor < baseline
            ):
                raise PublicationUnknown("Invalid publication boundary")
            receipt = {
                "ok": False, "status": "published", "outcome": "unknown",
                "confirmation_pending": True, "retryable": False,
                "topic": topic, "payload": payload, "binding_generation": generation,
                "published_sequence": cursor,
            }
            return await self._observe_after_publish(
                receipt, state_topic, timeout_seconds, still_active,
                started, expected_ieee, expected_endpoint,
            )
        except (SidecarUnavailable, BindingRevoked, TimeoutError, OSError) as exc:
            raise PublicationUnknown("Zigbee device effect unknown", published=receipt) from exc

    async def _observe_after_publish(
        self, published: dict[str, Any], state_topic: str, timeout_seconds: float,
        still_active: Callable[[], bool] | None,
        started: datetime, expected_ieee: str | None, expected_endpoint: str | None,
    ) -> dict[str, Any]:
        cursor = published["published_sequence"]
        payload = published["payload"]
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while asyncio.get_running_loop().time() < deadline:
            try:
                async with asyncio.timeout_at(deadline):
                    replay = await self.mqtt_messages([state_topic], after_sequence=cursor)
            except TimeoutError:
                break
            if still_active is not None and not still_active():
                raise BindingRevoked
            if replay.get("binding_generation") != published["binding_generation"]:
                raise PublicationUnknown("MQTT binding changed after publication")
            messages = list(fresh_messages(replay, [state_topic], cursor))
            cursor = replay["sequence"]
            if messages:
                observed = messages[-1].get("payload")
                # Sequence and PUBACK remain mandatory. Explicit clocks can veto
                # convergence, but can never prove which cached fields changed.
                for record in (messages[-1], observed):
                    if not isinstance(record, dict):
                        continue
                    if not matches_identity(record, expected_ieee, expected_endpoint):
                        raise PublicationUnknown("Conflicting Zigbee confirmation identity")
                    for field in REPORT_CLOCKS:
                        if field in record:
                            stamp = parse_source_time(record[field])
                            if stamp is None or not started <= stamp <= datetime.now(UTC):
                                raise PublicationUnknown("Invalid Zigbee confirmation time")
                if (
                    isinstance(observed, dict)
                    and observed.get("availability", "online") in ("online", True)
                    and all(type(observed.get(key)) is type(value) and observed[key] == value
                            for key, value in payload.items())
                ):
                    # Zigbee2MQTT can echo an optimistic set or merge a cached
                    # property. Even an exact post-PUBACK match is not device proof.
                    return {
                        **published,
                        "observed_sequence": messages[-1]["sequence"],
                        "observed": {key: observed.get(key) for key in payload},
                    }
            await asyncio.sleep(min(0.05, deadline - asyncio.get_running_loop().time()))
        raise SidecarUnavailable(
            "No matching Zigbee2MQTT report before timeout"
        )

    async def _safe_snapshot(self) -> dict[str, Any]:
        try:
            return await self.snapshot()
        except SidecarUnavailable:
            return {}

    async def _get_json(self, path: str) -> Any:
        url = f"{self.base_url}{path}"
        headers = self._headers()
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds, verify=self._ssl_context,
                follow_redirects=False, trust_env=False,
            ) as client:
                response = await client.get(url, headers=headers)
                response.raise_for_status()
                return response.json()
        except (httpx.RequestError, httpx.HTTPStatusError, ValueError) as exc:
            raise SidecarUnavailable(f"Unable to reach Zigbee2MQTT sidecar at {url}") from exc

    async def _post_json(self, path: str, payload: dict[str, Any]) -> Any:
        url = f"{self.base_url}{path}"
        headers = self._headers()
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds, verify=self._ssl_context,
                follow_redirects=False, trust_env=False,
            ) as client:
                response = await client.post(url, headers=headers, json=payload)
                if path == "/v1/mqtt/messages" and response.status_code == 403:
                    raise TopicScopeDenied("Zigbee2MQTT denied the configured MQTT topic")
                response.raise_for_status()
                return response.json()
        except (httpx.RequestError, httpx.HTTPStatusError, ValueError) as exc:
            raise SidecarUnavailable(f"Unable to reach Zigbee2MQTT sidecar at {url}") from exc


class SidecarMessageSubscriber:
    def __init__(
        self,
        *,
        base_url: str,
        topics: list[str],
        on_message: Callable[[str, Any], None],
        on_gap: Callable[[dict[str, int]], None] | None = None,
        token: str | None = None,
        poll_interval_seconds: float = 1.0,
    ) -> None:
        self.client = Zigbee2MqttSidecarClient(base_url=base_url, token=token)
        self.topics = list(dict.fromkeys(topics))
        self.on_message = on_message
        self.on_gap = on_gap
        self.on_unavailable: Callable[[], None] | None = None
        self._initialized = False
        self._generation: str | None = None
        self._journal_id: str | None = None
        self._cursor_lock = threading.RLock()
        self._revision = 0
        self.poll_interval_seconds = poll_interval_seconds
        self.status = "stopped"
        self.message: str | None = None
        self.started_at: datetime | None = None
        self._after_sequence = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._gap: dict[str, int] | None = None
        self._consecutive_failures = 0

    def start(self) -> None:
        if not self.topics:
            self.message = "no subscriptions"
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self.status = "starting"
        self.started_at = datetime.now(UTC)

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._thread = None
        self.status = "stopped"

    def snapshot(self) -> dict[str, Any]:
        return {
            "sidecar_url": self.client.base_url,
            "status": self.status,
            "message": self.message,
            "topics": self.topics,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "sequence": self._after_sequence,
            "gap": self._gap,
        }

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                gap_detected = self._poll_once()
                self._consecutive_failures = 0
                self.status = "degraded" if gap_detected else "running"
                self.message = "mqtt_journal_gap" if gap_detected else None
            except SidecarUnavailable as exc:
                self._consecutive_failures += 1
                self.status = "error"
                self.message = str(exc)
            delay = min(
                30.0,
                self.poll_interval_seconds * (2 ** min(self._consecutive_failures, 5)),
            )
            self._stop.wait(delay)

    def _checkpoint(self):
        with self._cursor_lock:
            return self._revision, self._after_sequence

    def _invalidate(self, revision):
        with self._cursor_lock:
            if revision != self._revision or self._stop.is_set():
                return
            self._revision += 1
            self._initialized = False
            if self.on_unavailable and not self._consecutive_failures:
                self.on_unavailable()

    async def refresh(self) -> None:
        revision, after = self._checkpoint()
        try:
            payload = await self.client.mqtt_messages(self.topics, after_sequence=after)
            self._consume(payload, revision)
        except SidecarUnavailable:
            self._invalidate(revision)
            raise

    def _poll_once(self) -> bool:
        revision, after = self._checkpoint()
        try:
            return self._consume(self._read_messages(after), revision)
        except SidecarUnavailable:
            self._invalidate(revision)
            raise

    def _read_messages(self, after: int) -> dict[str, Any]:
        url = f"{self.client.base_url}/v1/mqtt/messages"
        headers = self.client._headers()
        try:
            with httpx.Client(
                timeout=self.client.timeout_seconds, verify=self.client._ssl_context,
                follow_redirects=False, trust_env=False,
            ) as client:
                response = client.post(
                    url,
                    headers=headers,
                    json={
                        "topics": self.topics,
                        "after_sequence": after,
                    },
                )
                response.raise_for_status()
                payload = response.json()
        except (httpx.RequestError, httpx.HTTPStatusError, ValueError) as exc:
            raise SidecarUnavailable(
                f"Unable to reach Zigbee2MQTT sidecar at {url}"
            ) from exc
        return payload

    def _consume(self, payload, revision) -> bool:
        # Only one of two overlapping reads can advance this subscription.
        with self._cursor_lock:
            if revision != self._revision or self._stop.is_set():
                return self._gap is not None
            gap = self._apply_replay(payload)
            self._revision += 1
            return gap

    def _apply_replay(self, payload) -> bool:
        cursor = journal_cursor(payload)
        generation = payload.get("binding_generation")
        journal_id = payload.get("journal_id")
        continuous = self._initialized and continuous_replay(
            payload, self._after_sequence, self._generation, self._journal_id,
        )
        gap = payload.get("gap")
        if gap is not None and not (
            isinstance(gap, dict)
            and isinstance(gap.get("from_sequence"), int)
            and isinstance(gap.get("to_sequence"), int)
        ):
            raise SidecarUnavailable("Zigbee2MQTT sidecar returned an invalid journal gap")
        self._gap = dict(gap) if gap else None
        if self._gap and self.on_gap:
            self.on_gap(dict(self._gap))
        elif self._initialized and (not continuous or generation != self._generation):
            if self.on_unavailable:
                self.on_unavailable()
        # A journal has no per-observation timestamp. Establish a baseline on
        # startup and after outages rather than replaying history as live events.
        if continuous:
            for message in fresh_messages(payload, self.topics, self._after_sequence):
                self.on_message(message["topic"], message.get("payload"))
        self._after_sequence = cursor
        self._generation = generation
        self._journal_id = journal_id
        self._initialized = True
        return self._gap is not None


def _sidecar_ssl_context(base_url: str) -> ssl.SSLContext | bool:
    if not base_url.lower().startswith("https://"):
        return True
    ca_file = str(
        os.getenv("PIPHI_ZIGBEE2MQTT_SIDECAR_CA_FILE")
        or os.getenv("PIPHI_ZIGBEE2MQTT_SIDECAR_CA")
        or ""
    ).strip() or None
    cert_file = str(
        os.getenv("PIPHI_ZIGBEE2MQTT_SIDECAR_CERT_FILE")
        or os.getenv("PIPHI_ZIGBEE2MQTT_SIDECAR_CERT")
        or ""
    ).strip() or None
    key_file = str(
        os.getenv("PIPHI_ZIGBEE2MQTT_SIDECAR_KEY_FILE")
        or os.getenv("PIPHI_ZIGBEE2MQTT_SIDECAR_KEY")
        or ""
    ).strip() or None
    if bool(cert_file) != bool(key_file):
        raise ValueError("Sidecar client certificate and key must be configured together.")
    context = ssl.create_default_context(cafile=ca_file)
    if cert_file and key_file:
        context.load_cert_chain(certfile=cert_file, keyfile=key_file)
    return context
