from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from tunnel_fake import ControlledClock, NetworkDisabledTunnelFake
from xknx.dpt.payload import DPTArray, DPTBinary
from xknx.io.data_connection import SequenceVerdict
from xknx.knxip import KNXIPFrame
from xknx.knxip.tunnelling_request import TunnellingRequest

from piphi_network_knx.protocol import decode_value, encode_value
from piphi_network_knx.schemas import DptType

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "knxnetip-xknx-4.1.1.json").read_text()
)


def _payload_value(payload: DPTArray | DPTBinary) -> str | bool:
    if isinstance(payload, DPTBinary):
        return bool(payload.value)
    return bytes(payload.value).hex()


def test_frozen_fixture_provenance_and_upstream_serialization() -> None:
    assert FIXTURE["provenance"]["commit"] == "e3d8212777160af85ea2ecb4e5b9c01d7e600b03"
    for vector in FIXTURE["tunnel_frames"]:
        raw = bytes.fromhex(vector["frame_hex"])
        frame, remainder = KNXIPFrame.from_knx(raw)
        assert remainder == b""
        assert isinstance(frame.body, TunnellingRequest)
        assert frame.body.sequence_counter == vector["sequence"]
        assert frame.body.communication_channel_id == vector["channel"]
        assert frame.body.raw_cemi.hex() == vector["raw_cemi_hex"]
        assert frame.to_knx() == raw

    for vector in FIXTURE["dpt_vectors"]:
        payload = encode_value(DptType(vector["dpt"]), vector["value"])
        expected = vector.get("payload_hex", vector.get("payload"))
        assert _payload_value(payload) == expected


def test_network_disabled_tunnel_session_sequence_duplicate_and_reconnect() -> None:
    frames = [bytes.fromhex(item["frame_hex"]) for item in FIXTURE["tunnel_frames"][:2]]
    clock = ControlledClock()
    tunnel = NetworkDisabledTunnelFake(clock, reconnect_backoff=3)
    tunnel.connect(channel=7)

    assert tunnel.receive(frames[0]) is SequenceVerdict.EXPECTED
    assert tunnel.receive(frames[0]) is SequenceVerdict.REPEATED
    assert tunnel.delivered_cemi == [bytes.fromhex("2900bc")]
    assert tunnel.acknowledgements == [0, 0]

    out_of_order = KNXIPFrame.init_from_body(
        TunnellingRequest(communication_channel_id=7, sequence_counter=9, raw_cemi=b"ignored")
    ).to_knx()
    assert tunnel.receive(out_of_order) is SequenceVerdict.OUT_OF_ORDER
    clock.advance(2.99)
    tunnel.tick()
    assert tunnel.reconnects == 0
    clock.advance(0.01)
    tunnel.tick()
    assert tunnel.reconnects == 1
    assert tunnel.receive(frames[0]) is SequenceVerdict.EXPECTED


def test_tunnel_fake_drops_malformed_wrong_channel_and_trailing_data() -> None:
    tunnel = NetworkDisabledTunnelFake(ControlledClock())
    tunnel.connect(channel=7)
    assert tunnel.receive(b"not-knx") is None
    frame = KNXIPFrame.init_from_body(
        TunnellingRequest(communication_channel_id=8, sequence_counter=0, raw_cemi=b"x")
    ).to_knx()
    assert tunnel.receive(frame) is None
    assert tunnel.receive(frame + b"trailing") is None
    assert tunnel.malformed_frames == 2
    assert not tunnel.delivered_cemi


@given(st.booleans())
def test_dpt1_round_trip_property(value: bool) -> None:
    assert decode_value(DptType.SWITCH, encode_value(DptType.SWITCH, value)) is value


@given(st.floats(min_value=0, max_value=100, allow_nan=False, allow_infinity=False))
def test_dpt5_round_trip_property(value: float) -> None:
    decoded = float(decode_value(DptType.SCALING, encode_value(DptType.SCALING, value)))
    assert decoded == pytest.approx(value, abs=1.0)


@given(st.floats(min_value=-273, max_value=670433.28, allow_nan=False, allow_infinity=False))
def test_dpt9_round_trip_property(value: float) -> None:
    decoded = float(decode_value(DptType.TEMPERATURE, encode_value(DptType.TEMPERATURE, value)))
    assert decoded == pytest.approx(value, rel=0.004, abs=0.02)


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("dpt", [DptType.SCALING, DptType.TEMPERATURE])
def test_non_finite_numeric_values_fail_closed(dpt: DptType, value: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        encode_value(dpt, value)
