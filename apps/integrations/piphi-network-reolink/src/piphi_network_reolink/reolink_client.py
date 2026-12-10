from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
from collections.abc import Awaitable, Callable
from importlib import import_module
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as distribution_version
from typing import Any

from .security import SecurityPolicyError, tls_policy, validate_local_host
from .transport import PinnedHttpSessions

SAFE_FEATURES = {
    "battery",
    "floodLight",
    "ir_lights",
    "ptz",
    "siren",
    "siren_play",
    "snapshot",
    "status_led",
    "stream",
    "motion",
    "ai_animal",
    "ai_package",
    "ai_people",
    "ai_vehicle",
    "visitor",
}

logger = logging.getLogger(__name__)
SUPPORTED_SDK_VERSION = "0.23.1"


def _require_supported_sdk() -> None:
    try:
        supported = distribution_version("reolink-aio") == SUPPORTED_SDK_VERSION
    except PackageNotFoundError:
        supported = False
    if not supported:
        raise ReolinkSetupError("sdk_version_unsupported")


async def _close_baichuan_connection(baichuan: Any) -> None:
    if baichuan is None:
        return
    _require_supported_sdk()
    # Public logout may skip a currently unauthenticated connection even when
    # login_sucess remembers an earlier login. The pinned close is idempotent.
    # This hook only tears down an existing connection; it never creates one.
    connection = getattr(baichuan, "_connection", None)
    if connection is not None:
        try:
            await connection.close()
        except Exception as exc:  # noqa: BLE001 - never expose connection details
            logger.debug("reolink_prelogin_cleanup_failed error=%s", type(exc).__name__)
            raise ReolinkSetupError("connection_cleanup_failed") from None


async def _logout_upstream(host: Any) -> None:
    baichuan = getattr(host, "baichuan", None)
    try:
        await host.logout()
    except BaseException:
        # SDK logout does HTTP first. A TLS failure there must not strand an
        # already-open Baichuan connection; its public logout is independently safe.
        try:
            if baichuan is not None:
                await baichuan.logout()
        except Exception as exc:  # noqa: BLE001 - preserve the original failure
            logger.debug("reolink_baichuan_cleanup_failed error=%s", type(exc).__name__)
        raise
    finally:
        await _close_baichuan_connection(baichuan)


def _text(value: Any, fallback: str = "Unknown") -> str:
    normalized = str(value or "").strip()
    return normalized if normalized and normalized.upper() != "UNKNOWN" else fallback


def _stable_hash(value: Any) -> str | None:
    normalized = str(value or "").strip()
    if not normalized or normalized.upper() == "UNKNOWN":
        return None
    return hashlib.sha256(normalized.casefold().encode()).hexdigest()[:24]


def _safe(callable_or_value: Any, *args: Any) -> Any:
    try:
        return callable_or_value(*args) if callable(callable_or_value) else callable_or_value
    except Exception:  # noqa: BLE001 - optional upstream getters vary by model
        return None


class ReolinkSetupError(RuntimeError):
    """A sanitized, actionable setup failure safe to return to Core."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _setup_error_code(exc: Exception) -> str:
    if isinstance(exc, SecurityPolicyError):
        return exc.code
    status = getattr(exc, "status", None) or getattr(exc, "status_code", None)
    response = getattr(exc, "response", None)
    status = status or getattr(response, "status", None) or getattr(response, "status_code", None)
    if status == 401:
        return "invalid_auth"
    if status == 403:
        return "insufficient_permissions"
    if status == 429:
        return "rate_limited"
    if isinstance(status, int) and status >= 500:
        return "upstream_unavailable"
    name = type(exc).__name__
    if name in {"CredentialsInvalidError", "LoginError"}:
        return "invalid_auth"
    if name == "LoginAccountDeviceError":
        return "account_device_unsupported"
    if name == "LoginFirmwareError":
        return "firmware_update_required"
    if name == "LoginPrivacyModeError":
        return "privacy_mode_enabled"
    if name in {"InvalidParameterError", "NotSupportedError"}:
        return "unsupported_device"
    if name in {"ReolinkTimeoutError", "TimeoutError"}:
        return "connection_timeout"
    return "cannot_connect"


class ReolinkClient:
    """Narrow adapter around reolink_aio so runtime tests never require hardware."""

    def __init__(self, host: Any, transport: PinnedHttpSessions | None = None) -> None:
        self._host = host
        self._transport = transport
        self._callback_id: str | None = None

    @classmethod
    async def connect(
        cls,
        *,
        host: str,
        username: str,
        password: str,
        port: int | None = None,
        use_https: bool | None = None,
        timeout: int = 20,
    ) -> ReolinkClient:
        _require_supported_sdk()
        try:
            addresses = validate_local_host(host)
        except SecurityPolicyError as exc:
            raise ReolinkSetupError(exc.code) from exc
        tls_policy(use_https)
        # The pinned SDK formats HTTP URLs without IPv6 brackets and its
        # Baichuan UDP transport uses AF_INET. Do not silently re-resolve a
        # hostname to work around those limits or claim IPv6 qualification.
        address = next(
            (
                value
                for value in addresses
                if isinstance(ipaddress.ip_address(value), ipaddress.IPv4Address)
            ),
            None,
        )
        if address is None:
            raise ReolinkSetupError("ipv6_transport_unsupported")
        https = use_https is not False
        selected_port = port if port is not None else (443 if https else 80)
        transport = PinnedHttpSessions(
            hostname=host,
            address=address,
            use_https=https,
            port=selected_port,
            timeout=timeout,
        )
        host_type = import_module("reolink_aio.api").Host
        upstream = None
        try:
            upstream = host_type(
                host=address,
                username=username,
                password=password,
                port=selected_port,
                use_https=https,
                timeout=timeout,
                aiohttp_get_session_callback=transport.session,
            )
            await upstream.get_host_data()
            await upstream.get_states()
            client = cls(upstream, transport)
            snapshot = client.snapshot()
            if not snapshot["hardware_id"]:
                raise ReolinkSetupError("stable_identity_unavailable")
            return client
        except BaseException as exc:
            try:
                if upstream is not None:
                    await _logout_upstream(upstream)
            except Exception as logout_exc:  # noqa: BLE001 - setup cleanup must complete
                logger.debug("reolink_setup_logout_failed error=%s", type(logout_exc).__name__)
            finally:
                await transport.close()
            if not isinstance(exc, Exception):
                raise
            if isinstance(exc, ReolinkSetupError):
                raise
            raise ReolinkSetupError(_setup_error_code(exc)) from exc

    async def refresh(self) -> dict[str, Any]:
        await self._host.get_states()
        return self.snapshot()

    async def close(self) -> None:
        try:
            await self.unsubscribe()
        finally:
            try:
                await _logout_upstream(self._host)
            finally:
                if self._transport is not None:
                    await self._transport.close()

    async def subscribe(self, callback: Callable[[], Awaitable[None]], callback_id: str) -> bool:
        """Prefer Baichuan push and report False when this model cannot subscribe."""
        baichuan = getattr(self._host, "baichuan", None)
        if baichuan is None or not hasattr(baichuan, "register_callback"):
            return False
        loop = asyncio.get_running_loop()

        def pushed() -> None:
            loop.create_task(callback())

        try:
            baichuan.register_callback(callback_id, pushed)
            # Own registration before the SDK can suspend with a live subscription.
            self._callback_id = callback_id
            await baichuan.subscribe_events()
        except BaseException as exc:
            try:
                await self.unsubscribe()
            except Exception:
                if not isinstance(exc, Exception):
                    raise exc from None
                raise
            if not isinstance(exc, Exception):
                raise
            # Unsupported firmware falls back to polling, never swallow cancellation.
            return False
        return True

    async def unsubscribe(self) -> None:
        if self._callback_id is None:
            return
        baichuan = getattr(self._host, "baichuan", None)
        callback_id, self._callback_id = self._callback_id, None
        if baichuan is None:
            return
        try:
            baichuan.unregister_callback(callback_id)
            await baichuan.unsubscribe_events()
        except Exception:  # noqa: BLE001 - cleanup is bounded and best effort
            logger.debug("reolink_push_unsubscribe_failed error=cleanup")
        finally:
            await _close_baichuan_connection(baichuan)

    def snapshot(self) -> dict[str, Any]:
        channels = [self._channel_snapshot(channel) for channel in self._host.channels]
        try:
            mac_address = self._host.mac_address
        except Exception:  # noqa: BLE001 - MAC is optional on some models
            mac_address = None
        hardware_id = _stable_hash(mac_address)
        hardware_id = hardware_id or _stable_hash(_safe(lambda: self._host.uid))
        if len(channels) == 1 and not channels[0].get("hardware_id"):
            channels[0]["hardware_id"] = hardware_id
        channel_ids = [channel.get("hardware_id") for channel in channels]
        if any(not value for value in channel_ids):
            raise ReolinkSetupError("stable_channel_identity_unavailable")
        if len(set(channel_ids)) != len(channel_ids):
            raise ReolinkSetupError("duplicate_channel_identity")
        return {
            "connected": True,
            "camera_count": len(channels),
            "name": _text(self._host.nvr_name, "Reolink device"),
            "model": _text(self._host.model),
            "hardware": _text(_safe(lambda: self._host.hardware_version)),
            "firmware": _text(_safe(lambda: self._host.sw_version)),
            "hardware_id": hardware_id,
            "is_nvr": bool(self._host.is_nvr),
            "is_battery": bool(getattr(self._host, "is_battery", False)),
            "channels": channels,
        }

    def _channel_snapshot(self, channel: int) -> dict[str, Any]:
        raw_features = self._host.capabilities.get(channel, {}).get(None, set())
        feature_set = {getattr(item, "value", str(item)) for item in raw_features}
        detections: dict[str, bool] = {}
        detection_getters = {
            "motion": lambda: self._host.motion_detected(channel),
            "person": lambda: self._host.ai_detected(channel, "person"),
            "vehicle": lambda: self._host.ai_detected(channel, "vehicle"),
            "pet": lambda: self._host.ai_detected(channel, "dog_cat"),
            "package": lambda: self._host.ai_detected(channel, "package"),
            "visitor": lambda: self._host.visitor_detected(channel),
        }
        feature_gates = {
            "motion": {"motion"},
            "person": {"ai_people"},
            "vehicle": {"ai_vehicle"},
            "pet": {"ai_animal"},
            "package": {"ai_package"},
            "visitor": {"visitor"},
        }
        for detection, getter in detection_getters.items():
            if feature_set & feature_gates[detection]:
                detections[detection] = bool(_safe(getter))
        return {
            "channel": channel,
            "hardware_id": _stable_hash(_safe(getattr(self._host, "camera_uid", None), channel)),
            "name": _text(self._host.camera_name(channel), f"Camera {channel + 1}"),
            "model": _text(self._host.camera_model(channel)),
            "hardware": _text(_safe(getattr(self._host, "camera_hardware_version", None), channel)),
            "firmware": _text(self._host.camera_sw_version(channel)),
            "online": bool(self._host.camera_online(channel)),
            "sleeping": bool(_safe(getattr(self._host, "sleeping", None), channel)),
            "is_doorbell": bool(self._host.is_doorbell(channel)),
            "features": sorted(feature_set & SAFE_FEATURES),
            "detections": detections,
        }
