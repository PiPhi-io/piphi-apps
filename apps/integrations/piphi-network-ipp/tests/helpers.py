from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

from pyipp import Printer
from pyipp.enums import IppTag
from pyipp.serializer import construct_attribute

from piphi_network_ipp.client import PrinterSnapshot, normalize_printer

FIXTURES = Path(__file__).parent / "fixtures"
RUNTIME_HEADERS = {"X-Container-Id": "ipp-container", "X-PiPhi-Integration-Token": "runtime-token"}


def snapshot(**updates: Any) -> PrinterSnapshot:
    payload = json.loads((FIXTURES / "printer.json").read_text())
    payload.update(updates)
    payload["reasons"] = tuple(payload["reasons"])
    payload["markers"] = tuple(payload["markers"])
    payload["supported_counters"] = tuple(payload["supported_counters"])
    return PrinterSnapshot(**payload)


def ipp_fixture(name: str) -> PrinterSnapshot:
    """Parse an anonymized Get-Printer-Attributes fixture through aioipp."""
    payload = json.loads((FIXTURES / "ipp" / name).read_text())
    return normalize_printer(Printer.from_dict(payload))


TAGS = {
    "printer-uuid": IppTag.URI,
    "printer-state": IppTag.ENUM,
    "printer-state-reasons": IppTag.KEYWORD,
    "printer-state-message": IppTag.TEXT,
    "printer-name": IppTag.NAME,
    "printer-make-and-model": IppTag.TEXT,
    "printer-device-id": IppTag.TEXT,
    "printer-uri-supported": IppTag.URI,
    "printer-up-time": IppTag.INTEGER,
    "printer-firmware-string-version": IppTag.TEXT,
    "marker-names": IppTag.NAME,
    "marker-types": IppTag.KEYWORD,
    "marker-colors": IppTag.NAME,
    "marker-levels": IppTag.INTEGER,
    "marker-low-levels": IppTag.INTEGER,
    "marker-high-levels": IppTag.INTEGER,
    "printer-pages-completed": IppTag.INTEGER,
    "printer-impressions-completed": IppTag.INTEGER,
    "printer-media-sheets-completed": IppTag.INTEGER,
}


def ipp_response(attributes: dict[str, Any]) -> bytes:
    encoded = struct.pack(">bbhi", 2, 0, 0, 1)
    encoded += struct.pack(">b", IppTag.OPERATION.value)
    encoded += construct_attribute("attributes-charset", "utf-8", IppTag.CHARSET)
    encoded += construct_attribute("attributes-natural-language", "en", IppTag.LANGUAGE)
    encoded += struct.pack(">b", IppTag.PRINTER.value)
    for name, value in attributes.items():
        encoded += construct_attribute(name, value, TAGS[name])
    return encoded + struct.pack(">b", IppTag.END.value)


DEFAULT_IPP_ATTRIBUTES = {
    "printer-uuid": "urn:uuid:cfe92100-67c4-11d4-a45f-f8d027761251",
    "printer-state": 3,
    "printer-state-reasons": "none",
    "printer-name": "Test Printer",
    "printer-make-and-model": "Test HA-1000 Series",
    "printer-device-id": "MFG:TEST;MDL:HA-1000 Series;SN:555534593035345555;",
    "printer-uri-supported": "ipp://127.0.0.1:631/ipp/print",
    "printer-up-time": 30,
    "printer-firmware-string-version": "20.23.06HA",
    "marker-names": ["Black ink", "Cyan ink"],
    "marker-types": ["ink-cartridge", "ink-cartridge"],
    "marker-colors": ["#000000", "#00FFFF"],
    "marker-levels": [58, 91],
    "marker-low-levels": [10, 10],
    "marker-high-levels": [100, 100],
    "printer-pages-completed": 1234,
    "printer-impressions-completed": 2468,
    "printer-media-sheets-completed": 1234,
}


class FakeClient:
    def __init__(self, values: list[PrinterSnapshot | Exception]) -> None:
        self.values = values
        self.closed = False

    async def fetch(self) -> PrinterSnapshot:
        value = self.values.pop(0) if len(self.values) > 1 else self.values[0]
        if isinstance(value, Exception):
            raise value
        return value

    async def close(self) -> None:
        self.closed = True
