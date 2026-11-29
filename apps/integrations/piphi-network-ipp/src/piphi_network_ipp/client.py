from __future__ import annotations

import os
import socket
import ssl
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver
from pyipp import IPP, Printer

from .schemas import DeviceConfig
from .security import parse_printer_uri, validate_local_target


@dataclass(frozen=True)
class PrinterSnapshot:
    uuid: str
    serial: str | None
    name: str
    manufacturer: str | None
    model: str | None
    firmware: str | None
    state: str
    reasons: tuple[str, ...]
    message: str | None
    markers: tuple[dict[str, Any], ...]
    counters: dict[str, int | None]
    supported_counters: tuple[str, ...]


class PinnedResolver(AbstractResolver):
    """Resolve one validated hostname only to its initial private addresses."""

    def __init__(self, hostname: str, addresses: Sequence[str]) -> None:
        self._hostname = hostname.rstrip(".").lower()
        self._addresses = tuple(addresses)

    async def resolve(
        self,
        host: str,
        port: int = 0,
        family: socket.AddressFamily = socket.AF_UNSPEC,
    ) -> list[dict[str, Any]]:
        if host.rstrip(".").lower() != self._hostname:
            raise OSError("Pinned IPP resolver rejected an unexpected hostname")
        resolved = []
        for address in self._addresses:
            address_family = socket.AF_INET6 if ":" in address else socket.AF_INET
            if family not in (socket.AF_UNSPEC, address_family):
                continue
            resolved.append(
                {
                    "hostname": host,
                    "host": address,
                    "port": port,
                    "family": address_family,
                    "proto": socket.IPPROTO_TCP,
                    "flags": socket.AI_NUMERICHOST,
                }
            )
        if not resolved:
            raise OSError("Pinned IPP resolver has no address for this family")
        return resolved

    async def close(self) -> None:
        return None


def normalize_printer(printer: Printer) -> PrinterSnapshot:
    if not printer.info.uuid:
        raise ValueError("Printer did not report the stable printer-uuid attribute")
    reasons = printer.state.reasons
    normalized_reasons = tuple(str(item) for item in reasons) if isinstance(reasons, list) else (() if not reasons else (str(reasons),))
    counters = {
        "pages_completed": printer.counters.pages_completed,
        "impressions_completed": printer.counters.impressions_completed,
        "media_sheets_completed": printer.counters.media_sheets_completed,
        "monochrome_impressions_completed": printer.counters.impressions_completed_col.get("monochrome"),
        "color_impressions_completed": printer.counters.impressions_completed_col.get("full-color"),
    }
    supported_counters = list(printer.counters.supported)
    for source, capability in (
        ("monochrome", "monochrome_impressions_completed"),
        ("full-color", "color_impressions_completed"),
    ):
        if source in printer.counters.impressions_completed_col:
            supported_counters.append(capability)
    markers = tuple(
        {
            "id": marker.marker_id,
            "name": marker.name,
            "type": marker.marker_type,
            "color": marker.color,
            "level_percent": marker.level if 0 <= marker.level <= 100 else None,
            "low_level_percent": marker.low_level if marker.low_level >= 0 else None,
            "high_level_percent": marker.high_level if marker.high_level >= 0 else None,
        }
        for marker in printer.markers
    )
    return PrinterSnapshot(
        uuid=printer.info.uuid.lower(), serial=printer.info.serial, name=printer.info.name,
        manufacturer=printer.info.manufacturer, model=printer.info.model,
        firmware=printer.info.version, state=str(printer.state.printer_state),
        reasons=normalized_reasons, message=printer.state.message,
        markers=markers, counters=counters,
        supported_counters=tuple(dict.fromkeys(supported_counters)),
    )


class IPPPrinterClient:
    def __init__(self, config: DeviceConfig) -> None:
        uri, host, port, path = parse_printer_uri(config.uri)
        allow_loopback = os.getenv("PIPHI_IPP_ALLOW_LOOPBACK_FOR_TESTS") == "true" and os.getenv("PIPHI_ENV") != "production"
        addresses = validate_local_target(host, allow_loopback=allow_loopback)
        parsed = urlsplit(uri)
        context: ssl.SSLContext | bool = True
        if parsed.scheme == "ipps":
            context = ssl.create_default_context(cafile=config.ca_cert_path)
        connector = aiohttp.TCPConnector(
            ssl=context,
            resolver=PinnedResolver(host, addresses),
            use_dns_cache=True,
        )
        self._session = aiohttp.ClientSession(connector=connector)
        self._ipp = IPP(
            host=host, port=port, base_path=path, tls=parsed.scheme == "ipps",
            verify_ssl=True, username=config.username,
            password=config.password.get_secret_value() if config.password else None,
            request_timeout=config.request_timeout_seconds, session=self._session,
            user_agent="PiPhi-IPP/0.1.1",
        )

    async def fetch(self) -> PrinterSnapshot:
        return normalize_printer(await self._ipp.printer())

    async def close(self) -> None:
        await self._session.close()


def snapshot_dict(snapshot: PrinterSnapshot) -> dict[str, Any]:
    return asdict(snapshot)
