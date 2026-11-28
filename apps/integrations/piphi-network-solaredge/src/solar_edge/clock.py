from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass


class SystemClock:
    def now(self) -> dt.datetime:
        return dt.datetime.now(dt.timezone.utc)

    async def sleep(self, seconds: float) -> None:
        import asyncio

        await asyncio.sleep(seconds)

    def monotonic(self) -> float:
        return time.monotonic()


@dataclass(slots=True)
class FrozenClock:
    current: dt.datetime

    def now(self) -> dt.datetime:
        return self.current

    def monotonic(self) -> float:
        return self.current.timestamp()

    async def sleep(self, seconds: float) -> None:
        self.current += dt.timedelta(seconds=max(seconds, 0))

    def advance(self, **delta: float) -> None:
        self.current += dt.timedelta(**delta)
