"""Deterministic, network-disabled KNXnet/IP tunnel peer used only as test evidence."""

from __future__ import annotations

from dataclasses import dataclass, field

from xknx.io.data_connection import IncomingSequenceCounter, SequenceVerdict
from xknx.knxip import KNXIPFrame
from xknx.knxip.tunnelling_request import TunnellingRequest


@dataclass
class ControlledClock:
    now: float = 0.0

    def advance(self, seconds: float) -> None:
        self.now += seconds


@dataclass
class NetworkDisabledTunnelFake:
    clock: ControlledClock
    reconnect_backoff: float = 3.0
    channel: int | None = None
    acknowledgements: list[int] = field(default_factory=list)
    delivered_cemi: list[bytes] = field(default_factory=list)
    malformed_frames: int = 0
    out_of_order_frames: int = 0
    reconnects: int = 0
    _reconnect_at: float | None = None
    _sequence: IncomingSequenceCounter = field(default_factory=IncomingSequenceCounter)

    def connect(self, channel: int) -> None:
        self.channel = channel
        self._sequence.reset()
        self._reconnect_at = None

    def receive(self, raw_frame: bytes) -> SequenceVerdict | None:
        try:
            frame, remainder = KNXIPFrame.from_knx(raw_frame)
        except Exception:  # pinned parser exposes several malformed-frame exception classes
            self.malformed_frames += 1
            return None
        if remainder or not isinstance(frame.body, TunnellingRequest):
            self.malformed_frames += 1
            return None
        request = frame.body
        if self.channel is None or request.communication_channel_id != self.channel:
            return None
        verdict = self._sequence.evaluate(request.sequence_counter)
        if verdict is SequenceVerdict.EXPECTED:
            self._reconnect_at = None
            self.acknowledgements.append(request.sequence_counter)
            self.delivered_cemi.append(request.raw_cemi)
        elif verdict is SequenceVerdict.REPEATED:
            self.acknowledgements.append(request.sequence_counter)
        else:
            self.out_of_order_frames += 1
            self._reconnect_at = self.clock.now + self.reconnect_backoff
        return verdict

    def tick(self) -> None:
        if self._reconnect_at is not None and self.clock.now >= self._reconnect_at:
            self.reconnects += 1
            if self.channel is not None:
                self.connect(self.channel)
