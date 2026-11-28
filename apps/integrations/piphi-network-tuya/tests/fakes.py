from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any


@dataclass
class ControlledClock:
    current: datetime = datetime(2026, 11, 28, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.current

    def advance(self, *, seconds: int) -> None:
        self.current += timedelta(seconds=seconds)


class NetworkDisabledLanTransport:
    """Scripted LAN fake that never opens sockets."""

    def __init__(self, outcomes: list[Any]) -> None:
        self.outcomes = list(outcomes)
        self.writes: list[tuple[str, dict[str, Any]]] = []

    async def status(self) -> Any:
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def command(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.writes.append((name, dict(args)))
        return {"acknowledged": True}


class NetworkDisabledCloudTransport:
    """Scripted optional discovery/key-acquisition fake; never runtime control."""

    def __init__(self, devices: list[dict[str, Any]]) -> None:
        self.devices = devices
        self.calls = 0

    async def discover(self) -> list[dict[str, Any]]:
        self.calls += 1
        return [dict(device) for device in self.devices]
