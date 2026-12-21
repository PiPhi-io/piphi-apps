from __future__ import annotations

import asyncio
import ipaddress
import socket
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, cast

from aiohttp import ClientError, ClientSession, ClientTimeout, DigestAuthMiddleware, TCPConnector
from aiohttp.abc import AbstractResolver
from aioshelly.const import NOTIFY_WS_CLOSED
from aioshelly.exceptions import ShellyError
from aioshelly.rpc_device.wsrpc import RPCSource, WsRPC
from yarl import URL

from .schemas import DeviceConfig

SUPPORTED_COMPONENTS = frozenset({"switch", "input", "pm1", "em1", "em"})
SNAPSHOT_TIMEOUT = ClientTimeout(total=10, connect=5, sock_read=5)


class ShellyClientError(RuntimeError):
    pass


class ShellyAuthError(ShellyClientError):
    pass


class ShellyIdentityError(ShellyClientError):
    """The target could not be verified before dispatch."""


def device_mac(info: object) -> str:
    raw = info.get("mac") if isinstance(info, dict) else None
    mac = raw.replace(":", "").upper() if isinstance(raw, str) else ""
    if len(mac) != 12 or any(char not in "0123456789ABCDEF" for char in mac):
        raise ShellyIdentityError("Shelly.GetDeviceInfo returned an invalid MAC address")
    return mac


@dataclass(frozen=True)
class ShellySnapshot:
    device_info: dict[str, Any]
    config: dict[str, Any]
    status: dict[str, Any]
    methods: frozenset[str]


class ShellyClientProtocol(Protocol):
    async def connect(self, callback: Callable[[str, dict[str, Any] | None], None]) -> None: ...
    async def snapshot(self) -> ShellySnapshot: ...
    async def set_switch(
        self, channel: int, on: bool, *, expected_mac: str, on_dispatch: Callable[[], None]
    ) -> ShellySnapshot: ...
    async def close(self) -> None: ...


def is_local_address(value: str) -> bool:
    address = ipaddress.ip_address(value)
    return bool(
        (address.is_private or address.is_link_local)
        and not address.is_loopback
        and not address.is_multicast
        and not address.is_unspecified
    )


async def resolve_local_host(host: str, port: int) -> str:
    loop = asyncio.get_running_loop()
    try:
        resolved = await asyncio.wait_for(
            loop.getaddrinfo(host, port, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM),
            timeout=5,
        )
    except (OSError, TimeoutError) as exc:
        raise ShellyClientError("device host could not be resolved") from exc
    addresses = {str(item[4][0]) for item in resolved}
    if not addresses or any(not is_local_address(address) for address in addresses):
        raise ShellyClientError("device hostname resolved outside the local network")
    # Pin one checked address for the entire connection. A reconnect resolves again.
    return min(addresses, key=lambda value: (":" in value, value))


def build_ssl_context(config: DeviceConfig) -> ssl.SSLContext | bool:
    if config.scheme == "http":
        return False
    context = ssl.create_default_context(cafile=config.custom_ca_path)
    context.verify_mode = ssl.CERT_REQUIRED
    return context


class PinnedResolver(AbstractResolver):
    """Resolve one checked hostname to one prevalidated address for a connection."""

    def __init__(self, address: str) -> None:
        self.address = address

    async def resolve(
        self,
        host: str,
        port: int = 0,
        family: socket.AddressFamily = socket.AF_INET,
    ) -> list[dict[str, Any]]:
        return [
            {
                "hostname": host,
                "host": self.address,
                "port": port,
                "family": socket.AF_INET6 if ":" in self.address else socket.AF_INET,
                "proto": socket.IPPROTO_TCP,
                "flags": socket.AI_NUMERICHOST,
            }
        ]

    async def close(self) -> None:
        return None


class AioShellyClient:
    """Verified WebSocket status and control with local HTTP identity and configuration."""

    def __init__(self, config: DeviceConfig) -> None:
        self.config = config
        self._session: ClientSession | None = None
        self._rpc: WsRPC | None = None
        self._address: str | None = None
        self._device_info: dict[str, Any] | None = None
        self._ssl: ssl.SSLContext | bool = False

    async def _ensure_session(self) -> ClientSession:
        if self._session is None:
            if self._address is None:
                raise ShellyClientError("client address is not pinned")
            middlewares = ()
            if self.config.password_value:
                middlewares = (DigestAuthMiddleware("admin", self.config.password_value),)
            self._session = ClientSession(
                timeout=SNAPSHOT_TIMEOUT,
                middlewares=middlewares,
                trust_env=False,
                connector=TCPConnector(resolver=PinnedResolver(self._address), use_dns_cache=True),
            )
        return self._session

    def _url(self, path: str) -> URL:
        if self._address is None:
            raise ShellyClientError("client is not connected")
        return URL.build(
            scheme=self.config.scheme,
            host=self.config.host,
            port=self.config.port,
            path=path,
        )

    async def _http_rpc(self, method: str) -> dict[str, Any]:
        session = await self._ensure_session()
        try:
            async with session.post(
                self._url("/rpc"),
                json={"id": 1, "src": "piphi", "method": method},
                ssl=self._ssl,
                allow_redirects=False,
            ) as response:
                if response.status == 401:
                    raise ShellyAuthError("Shelly authentication failed")
                if response.status != 200:
                    raise ShellyClientError(
                        f"Shelly HTTP RPC failed with status {response.status}"
                    )
                payload = await response.json()
        except (ClientError, TimeoutError, ValueError) as exc:
            raise ShellyClientError("Shelly HTTP RPC transport failed") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("result"), dict):
            raise ShellyClientError("Shelly returned a malformed RPC response")
        return cast(dict[str, Any], payload["result"])

    async def connect(self, callback: Callable[[str, dict[str, Any] | None], None]) -> None:
        await self.close()
        self._address = await resolve_local_host(self.config.host, self.config.port)
        self._ssl = build_ssl_context(self.config)
        self._device_info = await self._http_rpc("Shelly.GetDeviceInfo")
        generation = int(self._device_info.get("gen", 0))
        if generation not in {2, 3, 4}:
            raise ShellyClientError("only mains-powered Shelly Gen2, Gen3, and Gen4 are supported")

        def on_notification(_source: RPCSource, method: str, params: dict | None) -> None:
            if self._rpc is rpc:
                callback(method, params)

        # aioshelly currently types verify_ssl as bool, while aiohttp accepts SSLContext.
        rpc = WsRPC(
            self.config.host,
            on_notification,
            port=self.config.port,
            verify_ssl=cast(Any, self._ssl),
        )
        session = await self._ensure_session()
        try:
            await rpc.connect(session)
            if self._device_info.get("auth_en"):
                password = self.config.password_value
                if not password:
                    raise ShellyAuthError("device authentication is enabled but no password was supplied")
                rpc.set_auth_data(
                    str(self._device_info.get("auth_domain") or self._device_info["id"]),
                    "admin",
                    password,
                )
            info = await rpc.call("Shelly.GetDeviceInfo", timeout=3)
            if not rpc.connected or device_mac(info) != device_mac(self._device_info):
                raise ShellyIdentityError("Shelly WebSocket target changed")
            self._rpc = rpc
        except ShellyError as exc:
            raise ShellyClientError("Shelly WebSocket connection failed") from exc
        finally:
            if self._rpc is not rpc:
                await rpc.disconnect()

    async def snapshot(self) -> ShellySnapshot:
        rpc = self._rpc
        if self._device_info is None or rpc is None or not rpc.connected:
            raise ShellyClientError("client is not connected")
        info = await self._http_rpc("Shelly.GetDeviceInfo")
        expected_mac = device_mac(info)
        if expected_mac != device_mac(self._device_info):
            raise ShellyIdentityError("resolved host now identifies a different Shelly device")
        config, methods_result = await asyncio.gather(
            self._http_rpc("Shelly.GetConfig"),
            self._http_rpc("Shelly.ListMethods"),
        )
        # HTTP requests may use different connections. Never attribute HTTP status
        # to a peer checked on another connection, even between matching MAC reads.
        try:
            status = await rpc.call("Shelly.GetStatus", timeout=5)
            peer = await rpc.call("Shelly.GetDeviceInfo", timeout=3)
        except ShellyError as exc:
            raise ShellyClientError("Shelly WebSocket snapshot failed") from exc
        final = await self._http_rpc("Shelly.GetDeviceInfo")
        if (
            rpc is not self._rpc
            or not rpc.connected
            or device_mac(peer) != expected_mac
            or device_mac(final) != expected_mac
        ):
            raise ShellyIdentityError("Shelly snapshot target changed")
        if not isinstance(status, dict):
            raise ShellyClientError("Shelly.GetStatus returned malformed data")
        methods = methods_result.get("methods")
        if not isinstance(methods, list) or any(not isinstance(item, str) for item in methods):
            raise ShellyClientError("Shelly.ListMethods returned malformed data")
        system_status = status.get("sys")
        wakeup_period = system_status.get("wakeup_period", 0) if isinstance(system_status, dict) else 0
        if isinstance(wakeup_period, (int, float)) and wakeup_period > 0:
            raise ShellyClientError("battery-powered and sleeping Shelly devices are not supported")
        return ShellySnapshot(info, config, status, frozenset(methods))

    async def set_switch(
        self, channel: int, on: bool, *, expected_mac: str, on_dispatch: Callable[[], None]
    ) -> ShellySnapshot:
        rpc = self._rpc
        if rpc is None or not rpc.connected:
            raise ShellyIdentityError("Shelly WebSocket is not connected")
        # HTTP and the command socket can have different peers after a lease change.
        try:
            async with asyncio.timeout(3):
                info = await rpc.call("Shelly.GetDeviceInfo", timeout=3)
        except (ShellyError, ClientError, RuntimeError, OSError, ValueError) as exc:
            raise ShellyIdentityError("Shelly WebSocket identity unavailable") from exc
        if rpc is not self._rpc or not rpc.connected or device_mac(info) != expected_mac:
            raise ShellyIdentityError("Shelly WebSocket target changed")
        # The command deadline can cancel this coroutine on either side of dispatch.
        on_dispatch()
        try:
            await rpc.call("Switch.Set", {"id": channel, "on": on}, timeout=5)
            if self._rpc is not rpc:
                raise ShellyClientError("Shelly command socket changed")
            snapshot = await self.snapshot()
            if device_mac(snapshot.device_info) != expected_mac:
                raise ShellyClientError("Shelly readback target changed")
            return snapshot
        except (ShellyError, ShellyIdentityError, ClientError) as exc:
            # Identity failures after dispatch are unknown outcomes, not safe refusals.
            raise ShellyClientError("Shelly switch outcome unknown") from exc

    async def close(self) -> None:
        rpc, self._rpc = self._rpc, None
        if rpc is not None:
            await rpc.disconnect()
        session, self._session = self._session, None
        if session is not None:
            await session.close()
        self._device_info = None
        self._address = None


def component_type(key: str) -> str | None:
    prefix, separator, suffix = key.partition(":")
    if separator != ":" or prefix not in SUPPORTED_COMPONENTS or not suffix.isdigit():
        return None
    if int(suffix) >= 200:  # Shelly dynamic/virtual component ID range.
        return None
    return prefix


def merge_status(base: dict[str, Any], partial: dict[str, Any]) -> dict[str, Any]:
    merged = {key: dict(value) if isinstance(value, dict) else value for key, value in base.items()}
    for key, value in partial.items():
        if key in {"ts", "dst"}:
            continue
        if component_type(key) is None and key != "sys":
            continue
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        elif isinstance(value, dict):
            merged[key] = dict(value)
    return merged


def is_ws_closed(method: str) -> bool:
    return method == NOTIFY_WS_CLOSED
