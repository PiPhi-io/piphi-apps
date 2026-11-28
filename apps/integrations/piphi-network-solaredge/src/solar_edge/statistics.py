from __future__ import annotations

from dataclasses import dataclass, field


def counter_delta(previous: float | None, current: float) -> tuple[float | None, bool]:
    """Return a non-negative interval delta and whether the source counter reset."""
    if current < 0:
        raise ValueError("counter values must be non-negative")
    if previous is None:
        return None, False
    if previous < 0:
        raise ValueError("counter values must be non-negative")
    if current < previous:
        return current, True
    return current - previous, False


@dataclass(slots=True)
class HistoricalSampleDeduplicator:
    capacity: int = 2048
    _seen: set[tuple[str, str]] = field(default_factory=set)
    _order: list[tuple[str, str]] = field(default_factory=list)

    def accept(self, metric: str, source_timestamp: str) -> bool:
        key = (metric, source_timestamp)
        if key in self._seen:
            return False
        self._seen.add(key)
        self._order.append(key)
        while len(self._order) > self.capacity:
            self._seen.remove(self._order.pop(0))
        return True
