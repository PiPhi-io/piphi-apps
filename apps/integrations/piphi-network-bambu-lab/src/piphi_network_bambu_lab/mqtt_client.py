"""Read-only Bambu LAN MQTT session with CA and printer-serial TLS checks."""

from __future__ import annotations

import asyncio
import json
import ssl
import threading
from collections.abc import Callable
from hashlib import sha256
from importlib.resources import files
from time import monotonic
from typing import Any

MAX_REPORT_BYTES = 65_536
PUSHALL_MIN_INTERVAL_SECONDS = 300
_refresh_lock = threading.Lock()
_refresh_deadlines: dict[str, float] = {}


def _reserve_refresh(serial: str) -> bool:
    # Paho reconnects and HTTP requests can race across old and new sessions.
    # Reserve before publish, including when its outcome will be uncertain.
    with _refresh_lock:
        now = monotonic()
        if serial in _refresh_deadlines and now < _refresh_deadlines[serial]:
            return False
        for expired in [key for key, end in _refresh_deadlines.items() if end <= now]:
            del _refresh_deadlines[expired]
        _refresh_deadlines[serial] = now + PUSHALL_MIN_INTERVAL_SECONDS
        return True


def peer_names(certificate: dict[str, Any]) -> set[str]:
    names = {
        str(value).upper()
        for kind, value in certificate.get("subjectAltName", ())
        if kind == "DNS"
    }
    for distinguished_name in certificate.get("subject", ()):
        for key, value in distinguished_name:
            if key == "commonName":
                names.add(str(value).upper())
    return names


class PrinterMqttSession:
    def __init__(
        self,
        *,
        host: str,
        serial: str,
        access_code: str,
        on_report: Callable[[dict[str, Any]], None],
        on_offline: Callable[[], None],
        on_failure: Callable[[str], None] | None = None,
    ) -> None:
        self.host = host
        self.serial = serial.upper()
        self._access_code = access_code
        self._on_report = on_report
        self._on_offline = on_offline
        self._on_failure = on_failure or (lambda _category: None)
        self._client: Any = None
        self.connected = False
        self._ready = threading.Event()
        self._startup_failure: str | None = None

    @property
    def report_topic(self) -> str:
        return f"device/{self.serial}/report"

    @property
    def request_topic(self) -> str:
        return f"device/{self.serial}/request"

    def verify_socket(self, sock: Any) -> None:
        certificate = sock.getpeercert()
        if not isinstance(certificate, dict) or self.serial not in peer_names(certificate):
            self._on_failure("tls_identity")
            raise ssl.CertificateError("printer certificate does not match configured serial")

    def start(self) -> None:
        import paho.mqtt.client as mqtt

        ca_path = files("piphi_network_bambu_lab").joinpath("bbl_ca.pem")
        context = ssl.create_default_context(cafile=str(ca_path))
        # The printer's certificate identifies its serial, not its LAN IP.
        # Paho completes TLS before on_socket_open; verify that serial there
        # before MQTT sends the access code.
        context.check_hostname = False
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"piphi-bambu-{sha256(self.serial.encode()).hexdigest()[:12]}",
        )
        # A serial mismatch must abort reconnect before _send_connect.
        client.suppress_exceptions = False
        client.tls_set_context(context)
        client.username_pw_set("bblp", self._access_code)
        client.reconnect_delay_set(min_delay=5, max_delay=60)
        client.on_socket_open = lambda _client, _userdata, sock: self.verify_socket(sock)
        client.on_connect = self._handle_connect
        client.on_connect_fail = lambda _client, _userdata: self._handle_disconnect("unreachable")
        client.on_disconnect = self._handle_paho_disconnect
        client.on_message = self._handle_message
        self._client = client
        client.connect_async(self.host, 8883, keepalive=30)
        client.loop_start()

    def stop(self) -> None:
        client, self._client = self._client, None
        self.connected = False
        if client is not None:
            client.disconnect()
            client.loop_stop()

    async def wait_ready(self, timeout: float = 10.0) -> None:
        ready = await asyncio.to_thread(self._ready.wait, timeout)
        if not ready:
            raise TimeoutError("printer MQTT connection timed out")
        if self._startup_failure is not None:
            raise ConnectionError(f"printer MQTT setup failed: {self._startup_failure}")

    def _handle_connect(self, client: Any, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any) -> None:
        code = getattr(reason_code, "value", reason_code)
        if code != 0:
            category = "invalid_auth" if code in {4, 5, 134, 135} else "mqtt_rejected"
            self._handle_disconnect(category)
            return
        self.connected = True
        self._startup_failure = None
        self._ready.set()
        client.subscribe(self.report_topic, qos=0)
        self.request_full_status()

    def _handle_paho_disconnect(self, _client: Any, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any) -> None:
        category = "transport_lost" if getattr(reason_code, "value", reason_code) else "stopped"
        self._handle_disconnect(category)

    def _handle_disconnect(self, category: str = "transport_lost") -> None:
        was_connected = self.connected
        self.connected = False
        if category != "stopped":
            if not was_connected:
                self._startup_failure = category
                self._ready.set()
            self._on_failure(category)
        self._on_offline()

    def _handle_message(self, _client: Any, _userdata: Any, message: Any) -> None:
        if message.topic != self.report_topic or len(message.payload) > MAX_REPORT_BYTES:
            return
        try:
            payload = json.loads(message.payload)
        except (ValueError, UnicodeDecodeError):
            return
        if isinstance(payload, dict):
            self._on_report(payload)

    def request_full_status(self) -> bool | None:
        """False means no publish attempted; None means delivery is uncertain."""
        if not self.connected or self._client is None:
            return False
        if not _reserve_refresh(self.serial):
            return False
        payload = {
            "pushing": {
                "sequence_id": "0",
                "command": "pushall",
                "version": 1,
                "push_target": 1,
            }
        }
        try:
            result = self._client.publish(self.request_topic, json.dumps(payload), qos=0)
            return True if result.rc == 0 else None
        except Exception:
            return None
