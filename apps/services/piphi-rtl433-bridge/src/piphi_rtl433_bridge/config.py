from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

import httpx


@dataclass(frozen=True)
class BridgeConfig:
    http_forward_enabled: bool
    runtime_ingest_url: str = field(repr=False)
    radio_band: str
    frequency: str
    rtl_sdr_device: str
    receiver_gain: str
    protocol_ids: tuple[str, ...]
    rtl433_command: list[str]
    forward_timeout_seconds: float
    retry_delay_seconds: float
    startup_delay_seconds: float
    extra_headers: dict[str, str] = field(repr=False)
    mqtt_enabled: bool
    mqtt_hostname: str
    mqtt_port: int
    mqtt_username: str | None = field(repr=False)
    mqtt_password: str | None = field(repr=False)
    mqtt_client_id: str | None
    mqtt_qos: int
    mqtt_topic_root: str
    max_forward_attempts: int
    queue_size: int
    dedup_window_seconds: float
    max_packet_bytes: int


DEFAULT_RUNTIME_INGEST_URL = "http://127.0.0.1:8090/ingest/rtl433"
DEFAULT_RADIO_BAND = "433mhz"
DEFAULT_FREQUENCY = "433.92M"
DEFAULT_MQTT_TOPIC_ROOT = "piphi/sources/rtl433"
MAX_PROTOCOL_ID = 398
FREQUENCY_RE = re.compile(
    r"^(?:[2-9][0-9]|[1-9][0-9]{2}|1[0-6][0-9]{2}|17[0-5][0-9]|176[0-6])(?:\.[0-9]{1,6})?M$",
    re.IGNORECASE,
)
DEVICE_SERIAL_RE = re.compile(r"^serial=[A-Za-z0-9._:-]{1,64}$")
RADIO_BAND_PRESETS = {
    "315mhz": "315M",
    "433mhz": DEFAULT_FREQUENCY,
    "868mhz": "868M",
    "915mhz": "915M",
}


def reject_legacy_simulation() -> None:
    if "RTL433_SIMULATION_MODE" in os.environ:
        raise ValueError("RTL433_SIMULATION_MODE is unsupported; remove it to use a real receiver.")


def load_bridge_config() -> BridgeConfig:
    reject_legacy_simulation()
    config = build_bridge_config(
        http_forward_enabled=_parse_bool_env("HTTP_FORWARD_ENABLED", True),
        runtime_ingest_url=os.getenv("RUNTIME_INGEST_URL", DEFAULT_RUNTIME_INGEST_URL),
        radio_band=os.getenv("RADIO_BAND", DEFAULT_RADIO_BAND),
        custom_frequency=os.getenv("CUSTOM_FREQUENCY", ""),
        rtl_sdr_device=os.getenv("RTLSDR_DEVICE", "auto"),
        receiver_gain=os.getenv("RECEIVER_GAIN", "auto"),
        protocol_ids_text=os.getenv("RTL433_PROTOCOLS", ""),
        forward_timeout_seconds=float(os.getenv("FORWARD_TIMEOUT_SECONDS", "10")),
        retry_delay_seconds=float(os.getenv("RETRY_DELAY_SECONDS", "5")),
        startup_delay_seconds=float(os.getenv("STARTUP_DELAY_SECONDS", "2")),
        extra_headers_json=os.getenv("BRIDGE_EXTRA_HEADERS_JSON", ""),
        mqtt_enabled=_parse_bool_env("MQTT_ENABLED", False),
        mqtt_hostname=os.getenv("MQTT_HOSTNAME", "127.0.0.1"),
        mqtt_port=int(os.getenv("MQTT_PORT", "1883")),
        mqtt_username=os.getenv("MQTT_USERNAME") or None,
        mqtt_password=os.getenv("MQTT_PASSWORD") or None,
        mqtt_client_id=os.getenv("MQTT_CLIENT_ID") or None,
        mqtt_qos=int(os.getenv("MQTT_QOS", "0")),
        mqtt_topic_root=os.getenv("MQTT_TOPIC_ROOT", DEFAULT_MQTT_TOPIC_ROOT),
        max_forward_attempts=int(os.getenv("MAX_FORWARD_ATTEMPTS", "4")),
        queue_size=int(os.getenv("PACKET_QUEUE_SIZE", "256")),
        dedup_window_seconds=float(os.getenv("DEDUP_WINDOW_SECONDS", "2")),
        max_packet_bytes=int(os.getenv("MAX_PACKET_BYTES", "65536")),
    )
    return resolve_startup_config(config)


def resolve_startup_config(config: BridgeConfig) -> BridgeConfig:
    """Apply the same destination bindings and radio state to service and CLI."""
    token = os.getenv("RTL433_INGEST_TOKEN")
    if config.http_forward_enabled and (token or os.getenv("BRIDGE_EXTRA_HEADERS_JSON")):
        if config.runtime_ingest_url != os.getenv("RUNTIME_INGEST_URL", DEFAULT_RUNTIME_INGEST_URL):
            raise ValueError("Cannot override RUNTIME_INGEST_URL with configured HTTP credentials.")
        if token:
            headers = {
                key: value
                for key, value in config.extra_headers.items()
                if key.lower() != "x-piphi-bridge-token"
            }
            headers["X-PiPhi-Bridge-Token"] = token
            _validate_headers(headers)
            config = replace(config, extra_headers=headers)
    if (
        config.mqtt_enabled
        and (os.getenv("MQTT_PASSWORD") or os.getenv("MQTT_USERNAME"))
        and (
            config.mqtt_hostname != os.getenv("MQTT_HOSTNAME", "127.0.0.1")
            or config.mqtt_port != int(os.getenv("MQTT_PORT", "1883"))
        )
    ):
        raise ValueError("Cannot override the MQTT broker with configured MQTT credentials.")

    return _restore_radio_state(config)


def _restore_radio_state(config: BridgeConfig) -> BridgeConfig:
    state_path = str(os.getenv("PIPHI_RTL433_STATE_PATH") or "").strip()
    if not state_path:
        return config
    try:
        persisted = json.loads(Path(state_path).read_text(), object_pairs_hook=_unique_state_keys)
    except FileNotFoundError:
        # The container's state volume is empty on first boot.
        return config
    except (OSError, ValueError, RecursionError):
        raise ValueError("Cannot read radio state.") from None
    if not isinstance(persisted, dict) or not persisted:
        raise ValueError("Invalid radio state.")
    # A legacy lab state must never fall back to starting the real receiver.
    for key in ("simulation_mode", "RTL433_SIMULATION_MODE"):
        if key in persisted:
            raise ValueError(f"{key} is unsupported in radio state.")
    allowed = {"frequency", "rtlsdr_device", "receiver_gain", "rtl433_protocols"}
    for key, value in persisted.items():
        if key not in allowed or not isinstance(value, str):
            raise ValueError("Invalid radio state.")
        if not value.strip() and key != "rtl433_protocols":
            raise ValueError("Invalid radio state.")
    try:
        return reconfigure_bridge_config(
            config,
            frequency=persisted.get("frequency"),
            rtl_sdr_device=persisted.get("rtlsdr_device"),
            receiver_gain=persisted.get("receiver_gain"),
            protocol_ids_text=persisted.get("rtl433_protocols"),
        )
    except ValueError:
        raise ValueError("Invalid radio state.") from None


def _unique_state_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate radio state key.")
    return result


def _validate_headers(headers: dict[str, str]) -> None:
    for name, value in headers.items():
        if (
            not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)
            or name.lower()
            in {"host", "proxy-authorization", "transfer-encoding", "content-length"}
            or not value.isascii()
            or not value.isprintable()
            or value != value.strip()
        ):
            raise ValueError("Invalid or reserved HTTP header.")


def _validate_ingest_url(value: str) -> None:
    try:
        url = httpx.URL(value)
        if (
            url.scheme in {"http", "https"}
            and url.host
            and not url.userinfo
            and (url.port is None or 1 <= url.port <= 65535)
            and not re.search(r"[\s\\?#@]", value)
        ):
            return
    except (httpx.InvalidURL, ValueError):
        pass
    raise ValueError("RUNTIME_INGEST_URL must be an HTTP(S) endpoint without credentials or query.")


def build_bridge_config(
    *,
    http_forward_enabled: bool,
    runtime_ingest_url: str,
    radio_band: str = DEFAULT_RADIO_BAND,
    custom_frequency: str = "",
    rtl_sdr_device: str = "auto",
    receiver_gain: str = "auto",
    protocol_ids_text: str = "",
    protocol_ids: tuple[str, ...] | list[str] | None = None,
    forward_timeout_seconds: float,
    retry_delay_seconds: float,
    startup_delay_seconds: float,
    extra_headers_json: str = "",
    extra_headers: dict[str, str] | None = None,
    mqtt_enabled: bool = False,
    mqtt_hostname: str = "127.0.0.1",
    mqtt_port: int = 1883,
    mqtt_username: str | None = None,
    mqtt_password: str | None = None,
    mqtt_client_id: str | None = None,
    mqtt_qos: int = 0,
    mqtt_topic_root: str = DEFAULT_MQTT_TOPIC_ROOT,
    max_forward_attempts: int = 4,
    queue_size: int = 256,
    dedup_window_seconds: float = 2.0,
    max_packet_bytes: int = 65_536,
) -> BridgeConfig:
    reject_legacy_simulation()
    merged_headers = parse_extra_headers(extra_headers_json)
    if extra_headers:
        merged_headers.update(extra_headers)
    if http_forward_enabled:
        _validate_ingest_url(runtime_ingest_url)
        _validate_headers(merged_headers)
    normalized_protocol_ids = validate_protocol_ids(
        tuple(protocol_ids or parse_protocol_ids(protocol_ids_text))
    )
    frequency = resolve_frequency(radio_band=radio_band, custom_frequency=custom_frequency)
    normalized_device = validate_rtlsdr_device(rtl_sdr_device)
    normalized_gain = validate_receiver_gain(receiver_gain)
    if http_forward_enabled == mqtt_enabled:
        raise ValueError(
            "Exactly one authoritative forwarding transport (HTTP or MQTT) must be enabled."
        )
    if not 1 <= max_forward_attempts <= 10:
        raise ValueError("MAX_FORWARD_ATTEMPTS must be between 1 and 10.")
    if not 1 <= queue_size <= 4096:
        raise ValueError("PACKET_QUEUE_SIZE must be between 1 and 4096.")
    if not 0 <= dedup_window_seconds <= 60:
        raise ValueError("DEDUP_WINDOW_SECONDS must be between 0 and 60.")
    if not 1024 <= max_packet_bytes <= 1_048_576:
        raise ValueError("MAX_PACKET_BYTES must be between 1024 and 1048576.")
    rtl433_command = build_rtl433_command(
        frequency=frequency,
        rtl_sdr_device=normalized_device,
        receiver_gain=normalized_gain,
        protocol_ids=normalized_protocol_ids,
    )
    return BridgeConfig(
        http_forward_enabled=http_forward_enabled,
        runtime_ingest_url=runtime_ingest_url,
        radio_band=normalize_radio_band(radio_band),
        frequency=frequency,
        rtl_sdr_device=normalized_device,
        receiver_gain=normalized_gain,
        protocol_ids=normalized_protocol_ids,
        rtl433_command=rtl433_command,
        forward_timeout_seconds=forward_timeout_seconds,
        retry_delay_seconds=retry_delay_seconds,
        startup_delay_seconds=startup_delay_seconds,
        extra_headers=merged_headers,
        mqtt_enabled=mqtt_enabled,
        mqtt_hostname=mqtt_hostname,
        mqtt_port=mqtt_port,
        mqtt_username=mqtt_username,
        mqtt_password=mqtt_password,
        mqtt_client_id=mqtt_client_id,
        mqtt_qos=mqtt_qos,
        mqtt_topic_root=mqtt_topic_root.rstrip("/"),
        max_forward_attempts=max_forward_attempts,
        queue_size=queue_size,
        dedup_window_seconds=dedup_window_seconds,
        max_packet_bytes=max_packet_bytes,
    )


def reconfigure_bridge_config(
    config: BridgeConfig,
    *,
    frequency: str | None = None,
    rtl_sdr_device: str | None = None,
    receiver_gain: str | None = None,
    protocol_ids_text: str | None = None,
) -> BridgeConfig:
    """Return a bridge config with discovery-time radio settings applied."""

    selected_band = config.radio_band
    selected_custom_frequency = config.frequency if config.radio_band == "custom" else ""
    if frequency is not None and frequency.strip():
        selected_band, selected_custom_frequency = parse_frequency_selection(frequency)

    return build_bridge_config(
        http_forward_enabled=config.http_forward_enabled,
        runtime_ingest_url=config.runtime_ingest_url,
        radio_band=selected_band,
        custom_frequency=selected_custom_frequency,
        rtl_sdr_device=rtl_sdr_device if rtl_sdr_device is not None else config.rtl_sdr_device,
        receiver_gain=receiver_gain if receiver_gain is not None else config.receiver_gain,
        protocol_ids_text=(
            protocol_ids_text if protocol_ids_text is not None else ",".join(config.protocol_ids)
        ),
        forward_timeout_seconds=config.forward_timeout_seconds,
        retry_delay_seconds=config.retry_delay_seconds,
        startup_delay_seconds=config.startup_delay_seconds,
        extra_headers=config.extra_headers,
        mqtt_enabled=config.mqtt_enabled,
        mqtt_hostname=config.mqtt_hostname,
        mqtt_port=config.mqtt_port,
        mqtt_username=config.mqtt_username,
        mqtt_password=config.mqtt_password,
        mqtt_client_id=config.mqtt_client_id,
        mqtt_qos=config.mqtt_qos,
        mqtt_topic_root=config.mqtt_topic_root,
        max_forward_attempts=config.max_forward_attempts,
        queue_size=config.queue_size,
        dedup_window_seconds=config.dedup_window_seconds,
        max_packet_bytes=config.max_packet_bytes,
    )


def _preset_band(value: str) -> str | None:
    # Only allow separators before the unit; never strip a sign or join digits.
    match = re.fullmatch(r"(315|433|43392|868|915)(?:[-_]?m(?:hz)?)?", value.lower())
    if not match:
        return None
    return "433mhz" if match[1] == "43392" else f"{match[1]}mhz"


def parse_frequency_selection(value: str) -> tuple[str, str]:
    """Accept a friendly band name or an rtl_433 custom frequency."""

    selected = str(value or "").strip()
    preset = _preset_band(selected)
    if preset:
        return preset, ""
    return "custom", resolve_frequency(radio_band="custom", custom_frequency=selected)


def normalize_radio_band(value: str) -> str:
    normalized = str(value or "").strip().lower()
    if normalized in {"custom", "manual"}:
        return "custom"
    preset = _preset_band(normalized)
    if not preset:
        raise ValueError("RADIO_BAND must be a supported preset or custom.")
    return preset


def resolve_frequency(*, radio_band: str, custom_frequency: str = "") -> str:
    normalized_band = normalize_radio_band(radio_band)
    if normalized_band == "custom":
        frequency = str(custom_frequency or "").strip()
        if not frequency:
            raise ValueError("CUSTOM_FREQUENCY is required when RADIO_BAND is custom.")
        normalized = frequency.upper()
        if not FREQUENCY_RE.fullmatch(normalized):
            raise ValueError("CUSTOM_FREQUENCY must be 20M through 1766M with up to six decimals.")
        return normalized
    return RADIO_BAND_PRESETS[normalized_band]


def normalize_auto_value(value: str | float | None) -> str:
    normalized = str(value or "").strip()
    return normalized or "auto"


def parse_protocol_ids(raw_value: str) -> tuple[str, ...]:
    if not raw_value.strip():
        return ()
    ids = tuple(token.strip() for token in raw_value.replace(";", ",").split(",") if token.strip())
    if not ids:
        raise ValueError("RTL433_PROTOCOLS must contain protocol IDs or be blank.")
    return ids


def validate_protocol_ids(protocol_ids: tuple[str, ...]) -> tuple[str, ...]:
    if len(protocol_ids) > 64:
        raise ValueError("At most 64 rtl_433 protocol IDs may be selected.")
    normalized: list[str] = []
    for raw_id in protocol_ids:
        value = str(raw_id).strip()
        if not value.isascii() or not value.isdecimal():
            raise ValueError("rtl_433 protocol IDs must be decimal integers.")
        protocol_id = int(value)
        if not 1 <= protocol_id <= MAX_PROTOCOL_ID:
            raise ValueError(f"rtl_433 protocol IDs must be between 1 and {MAX_PROTOCOL_ID}.")
        canonical = str(protocol_id)
        if canonical not in normalized:
            normalized.append(canonical)
    return tuple(normalized)


def validate_rtlsdr_device(value: str | float | None) -> str:
    normalized = normalize_auto_value(value)
    if normalized.lower() == "auto":
        return "auto"
    if normalized.isascii() and normalized.isdecimal() and 0 <= int(normalized) <= 31:
        return str(int(normalized))
    if DEVICE_SERIAL_RE.fullmatch(normalized):
        return normalized
    raise ValueError(
        "RTLSDR_DEVICE must be auto, an index from 0 to 31, or serial=<receiver-serial>."
    )


def validate_receiver_gain(value: str | float | None) -> str:
    normalized = normalize_auto_value(value)
    if normalized.lower() == "auto":
        return "auto"
    try:
        gain = float(normalized)
    except ValueError as exc:
        raise ValueError("RECEIVER_GAIN must be auto or a number from 0 through 60 dB.") from exc
    if not math.isfinite(gain) or not 0 <= gain <= 60:
        raise ValueError("RECEIVER_GAIN must be auto or a number from 0 through 60 dB.")
    return normalized


def build_rtl433_command(
    *,
    frequency: str,
    rtl_sdr_device: str,
    receiver_gain: str,
    protocol_ids: tuple[str, ...],
) -> list[str]:
    command = ["rtl_433", "-F", "json", "-f", frequency]
    device = normalize_auto_value(rtl_sdr_device)
    gain = normalize_auto_value(receiver_gain)
    if device.lower() != "auto":
        command.extend(["-d", device])
    if gain.lower() != "auto":
        command.extend(["-g", gain])
    for protocol_id in protocol_ids:
        command.extend(["-R", protocol_id])
    return command


def _header_object(pairs: list[tuple[str, object]]) -> dict[str, str]:
    headers: dict[str, str] = {}
    names: set[str] = set()
    for name, value in pairs:
        if name.lower() in names or not isinstance(value, str):
            raise ValueError("Expected unique string headers.")
        names.add(name.lower())
        headers[name] = value
    return headers


def parse_extra_headers(raw_value: str) -> dict[str, str]:
    raw_value = raw_value.strip()
    if not raw_value:
        return {}
    try:
        parsed = json.loads(raw_value, object_pairs_hook=_header_object)
        if isinstance(parsed, dict):
            _validate_headers(parsed)
            return parsed
    except (ValueError, RecursionError):
        pass
    raise ValueError("BRIDGE_EXTRA_HEADERS_JSON must be a JSON object of valid HTTP headers.")


def build_packets_topic(topic_root: str) -> str:
    return f"{topic_root.rstrip('/')}/packets"


def build_model_packets_topic(topic_root: str, model: str) -> str:
    safe_model = str(model).strip().replace("/", "_").replace(" ", "_")
    return f"{topic_root.rstrip('/')}/models/{safe_model}/packets"


def build_packet_envelope(packet: dict[str, object]) -> dict[str, object]:
    return {
        "source": "rtl433",
        "received_at": datetime.now(UTC).isoformat(),
        "model": packet.get("model"),
        "device_hint": {
            "model": packet.get("model"),
            "id": _first_present(packet, ("id", "device_id", "device", "sid", "unit")),
            "channel": _first_present(packet, ("channel", "subtype")),
        },
        "packet": dict(packet),
    }


def _first_present(payload: dict[str, object], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = payload.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _parse_bool_env(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}
