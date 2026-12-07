from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PushSignal:
    config_id: str
    event_id: str
    payload: dict[str, Any]


class BoundedPushQueue:
    """Bound memory, deduplicate bursts, and make overflow observable."""

    def __init__(self, *, maxsize: int = 128, dedupe_size: int = 512) -> None:
        self.queue: asyncio.Queue[PushSignal] = asyncio.Queue(maxsize=maxsize)
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._dedupe_size = dedupe_size
        self.dropped = 0
        self.duplicates = 0

    def offer(self, signal: PushSignal) -> bool:
        key = f"{signal.config_id}:{signal.event_id}"
        if key in self._seen:
            self.duplicates += 1
            return False
        self._seen[key] = None
        self._seen.move_to_end(key)
        while len(self._seen) > self._dedupe_size:
            self._seen.popitem(last=False)
        try:
            self.queue.put_nowait(signal)
        except asyncio.QueueFull:
            self.dropped += 1
            return False
        return True

    async def run(
        self,
        handler: Callable[[PushSignal], Awaitable[None]],
    ) -> None:
        while True:
            signal = await self.queue.get()
            try:
                await handler(signal)
            except Exception as exc:  # noqa: BLE001 - isolate signals, not cancellation
                logger.warning("reolink_push_handler_failed error=%s", type(exc).__name__)
            finally:
                self.queue.task_done()
