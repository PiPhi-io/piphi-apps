from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import Any

import aiohttp
from wled import WLED as VendorWLED
from wled import Device, WLEDError
from wled.exceptions import WLEDConnectionError
from wled.wled import _decode_response, _PresetsVersion
from yarl import URL

LOCAL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,251}\Z")
DENIED = {
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("169.254.170.2"),
    ipaddress.ip_address("fd00:ec2::254"),
}
PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "fc00::/7",
        "fe80::/10",
    )
)
Resolver = Callable[[str], Awaitable[set[str]]]


def normalize_mac(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9a-fA-F]{2}([:-]?)(?:[0-9a-fA-F]{2}\1){4}[0-9a-fA-F]{2}", value
    ):
        raise ValueError("WLED returned an invalid hardware MAC address")
    return value.replace(":", "").replace("-", "").lower()


def _allowed(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return address not in DENIED and any(address in network for network in PRIVATE_NETWORKS)


def local_endpoint(value: str) -> str:
    host = value.strip().lower().rstrip(".")
    if not host or any(char in host for char in "/?#@\\:"):
        raise ValueError("WLED host must be a local hostname or IP address without a URL or port")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not LOCAL_NAME.fullmatch(host) or ".." in host or not host.endswith((".local", ".lan")):
            raise ValueError("WLED hostname must end in .local or .lan") from None
    else:
        if not _allowed(str(address)):
            raise ValueError("WLED must use a private or link-local address")
    return host


async def resolve_local(host: str) -> set[str]:
    try:
        return {str(ipaddress.ip_address(host))}
    except ValueError:
        loop = asyncio.get_running_loop()
        records = await asyncio.wait_for(
            loop.getaddrinfo(host, 80, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM),
            timeout=3,
        )
        return {str(record[4][0]) for record in records}


class _InvalidObservation(ValueError):
    """The device did not supply a complete, unambiguous observation."""


def _validate_observation(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict) or not isinstance(data.get("info"), dict):
        raise _InvalidObservation("Missing WLED identity")
    normalize_mac(data["info"].get("mac"))
    state = data.get("state")
    if not isinstance(state, dict) or not isinstance(state.get("on"), bool):
        raise _InvalidObservation("Missing or invalid WLED power")
    segments = state.get("seg")
    if not isinstance(segments, list):
        raise _InvalidObservation("Missing or invalid WLED topology")
    seen: set[int] = set()
    for segment in segments:
        if not isinstance(segment, dict) or not isinstance(segment.get("on"), bool):
            raise _InvalidObservation("Missing or invalid WLED segment power")
        ident = segment.get("id")
        if type(ident) is not int or ident < 0 or ident in seen:
            raise _InvalidObservation("Missing, invalid or duplicate WLED segment ID")
        seen.add(ident)
    return data


async def _reject_redirect(*_args: Any) -> None:
    # The vendor WebSocket handshake uses ws_connect, which follows redirects.
    raise WLEDError("WLED redirect refused")


@dataclass
class WLED(VendorWLED):
    """Keep the 1.1.1 payload builders, catalog and listener, but own the wire."""

    observation: dict[str, Any] | None = field(default=None, init=False)
    _cache_mac: str | None = None
    _http_presets: tuple[_PresetsVersion, dict[str, Any]] | None = None
    _enriched: dict[str, Any] = field(default_factory=dict, init=False)

    async def request(
        self,
        uri: str = "",
        method: str = "GET",
        data: dict[str, Any] | None = None,
        *,
        params: Mapping[str, str | int] | None = None,
    ) -> Any:
        # VendorWLED.request retries POST and merges its echo into the live Device.
        if self.session is None or not _allowed(self.host):
            raise WLEDError("WLED endpoint is not pinned")
        url = URL.build(scheme="http", host=self.host, port=80, path=uri, query=params)
        try:
            async with (
                asyncio.timeout(self.request_timeout),
                self.session.request(method, url, json=data, allow_redirects=False) as response,
            ):
                if 300 <= response.status < 400:
                    raise WLEDError("WLED redirect refused")
                contents = await response.read()
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise WLEDConnectionError("WLED request failed") from exc
        result = _decode_response(
            method,
            uri,
            status=response.status,
            content_type=response.headers.get("Content-Type", ""),
            contents=contents,
        )
        if method == "GET" and uri in ("/json", "/json/si"):
            # update() enriches this dict with presets and catalog data in place.
            self.observation = deepcopy(_validate_observation(result))
            self._enriched = result
            mac = normalize_mac(result["info"]["mac"])
            if mac != self._cache_mac:
                self._cache_mac = mac
                self._catalog.clear()
                self._catalog_missing.clear()
                self._catalog_version = self._led_config_fetched = None
                self._presets_version = self._http_presets = None
            elif self._http_presets is not None and not self._check_presets_changed(result)[0]:
                result["presets"] = deepcopy(self._http_presets[1])
        return result

    async def update(self) -> Device:
        if self.session is None:
            trace = aiohttp.TraceConfig()
            trace.on_request_redirect.append(_reject_redirect)
            self.session = aiohttp.ClientSession(trust_env=False, trace_configs=[trace])
            self._close_session = True

        # The listener needs a live Device even while the GET is pending. Start
        # the parser with no prior Device. Stage all mutable enrichment privately;
        # the listener's preset version can advance independently of HTTP.
        reader = replace(
            self,
            _device=None,
            _client=None,
            _close_session=False,
            _catalog=deepcopy(self._catalog),
            _catalog_missing=self._catalog_missing.copy(),
            _presets_version=self._http_presets[0] if self._http_presets else None,
        )
        try:
            device = await VendorWLED.update(reader)
        except (LookupError, TypeError, AttributeError) as exc:
            raise _InvalidObservation("Invalid WLED device response") from exc
        live = deepcopy(device)
        presets = reader._enriched.get("presets")
        self._http_presets = (
            (reader._presets_version, deepcopy(presets))
            if reader._presets_version is not None and isinstance(presets, dict)
            else None
        )
        self._cache_mac = reader._cache_mac
        self._catalog = reader._catalog
        self._catalog_version = reader._catalog_version
        self._catalog_missing = reader._catalog_missing
        self._led_config_fetched = reader._led_config_fetched
        self._presets_version = reader._presets_version
        self._device = live
        self.observation = reader.observation
        return device


@dataclass(slots=True)
class SafeWLEDClient:
    host: str
    resolver: Resolver = resolve_local
    request_timeout: float = 8.0
    client: WLED | None = None
    resolved_address: str | None = None
    _last_read: WLED | None = field(default=None, init=False)
    _ws_generation: object | None = field(default=None, init=False)
    _ws_owner: ContextVar[object | None] = field(
        default_factory=lambda: ContextVar("wled_connection", default=None), init=False
    )

    @property
    def last_observation(self) -> dict[str, Any] | None:
        return self._last_read.observation if self._last_read is not None else None

    async def _get_client(self) -> WLED:
        addresses = await self.resolver(self.host)
        if not addresses or any(not _allowed(value) for value in addresses):
            raise ValueError("WLED host resolved outside the private local network")
        address = min(addresses)
        if self.client is None or address != self.resolved_address:
            if self.client is not None:
                await self.close()
            self.client = WLED(address, request_timeout=self.request_timeout)
            self.resolved_address = address
        return self.client

    async def update(self) -> Device:
        self._last_read = None
        client = await self._get_client()
        device = await client.update()
        self._last_read = client
        return device

    def _write_client(self) -> WLED:
        # Never resolve again between the identity read and the write.
        if (
            self._last_read is None
            or self.client is not self._last_read
            or getattr(self.client, "host", self.resolved_address) != self.resolved_address
        ):
            raise ValueError("WLED endpoint changed; a fresh identity check is required")
        return self._last_read

    async def connect(self) -> None:
        client = self._write_client() if self._last_read is not None else await self._get_client()
        await client.connect()
        if self.client is not client:
            await client.close()
            raise WLEDError("WLED endpoint changed during WebSocket connection")
        # The old listener's finally block may run after a new connection starts.
        self._ws_generation = object()
        self._ws_owner.set(self._ws_generation)

    async def listen(self, callback: Callable[[Device], None]) -> None:
        client = self.client
        generation = self._ws_owner.get()
        if client is None or generation is None or generation is not self._ws_generation:
            raise WLEDError("No current WLED WebSocket connection")

        def receive(device: Device) -> None:
            if self.client is client and generation is self._ws_generation:
                callback(device)

        await client.listen(receive)

    async def disconnect(self) -> None:
        generation = self._ws_owner.get()
        if generation is None:
            return
        self._ws_owner.set(None)
        if self.client is not None and generation is self._ws_generation:
            self._ws_generation = None
            await self.client.disconnect()

    async def close(self) -> None:
        # WLED.disconnect() only releases the WebSocket. Terminal cleanup
        # must also release the HTTP session allocated by update().
        client, self.client = self.client, None
        self._ws_generation = None
        if self._ws_owner.get() is not None:
            self._ws_owner.set(None)
        self._last_read = None
        self.resolved_address = None
        if client is not None:
            await client.close()

    async def master(self, **kwargs: Any) -> None:
        await self._write_client().master(**kwargs)

    async def segment(self, segment_id: int, **kwargs: Any) -> None:
        await self._write_client().segment(segment_id=segment_id, **kwargs)

    async def preset(self, preset: int | str) -> None:
        await self._write_client().preset(preset)
