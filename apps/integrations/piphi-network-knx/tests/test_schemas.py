from __future__ import annotations

import pytest
from pydantic import ValidationError

from piphi_network_knx.schemas import DeviceConfig


def _config(**updates):
    payload = {
        "id": "office",
        "host": "192.0.2.10",
        "allow_writes": True,
        "datapoints": [
            {
                "id": "light",
                "name": "Office light",
                "entity_type": "light",
                "dpt": "1.001",
                "state_address": "1/2/3",
                "command_address": "1/2/4",
                "writable": True,
            }
        ],
    }
    payload.update(updates)
    return payload


def test_valid_bounded_config() -> None:
    config = DeviceConfig.model_validate(_config())
    assert config.host == "192.0.2.10"
    assert config.datapoints[0].state_address == "1/2/3"


@pytest.mark.parametrize(
    "updates",
    [
        {"host": "gateway.local"},
        {"allow_writes": False},
        {
            "datapoints": [
                {
                    "id": "x",
                    "name": "x",
                    "entity_type": "sensor",
                    "dpt": "1.001",
                    "state_address": "1/1/1",
                }
            ]
        },
        {
            "datapoints": [
                {
                    "id": "x",
                    "name": "x",
                    "entity_type": "switch",
                    "dpt": "1.001",
                    "state_address": "32/0/0",
                }
            ]
        },
    ],
)
def test_invalid_or_unsafe_config_fails_closed(updates) -> None:
    with pytest.raises(ValidationError):
        DeviceConfig.model_validate(_config(**updates))


@pytest.mark.parametrize(
    "host",
    ["8.8.8.8", "127.0.0.1", "0.0.0.0", "224.0.23.12", "::1", "ff02::1"],
)
def test_gateway_ssrf_boundary_rejects_non_local_or_non_unicast_hosts(host: str) -> None:
    with pytest.raises(ValidationError, match="private or link-local unicast"):
        DeviceConfig.model_validate(_config(host=host))


def test_local_bind_must_be_trusted_and_match_gateway_family() -> None:
    with pytest.raises(ValidationError, match="same address family"):
        DeviceConfig.model_validate(_config(host="192.168.1.10", local_ip="fd00::10"))
    with pytest.raises(ValidationError, match="private or link-local unicast"):
        DeviceConfig.model_validate(_config(local_ip="127.0.0.1"))


def test_ambiguous_command_address_mappings_fail_closed() -> None:
    first = _config()["datapoints"][0]
    duplicate_command = {
        **first,
        "id": "second",
        "state_address": "1/2/5",
    }
    with pytest.raises(ValidationError, match="command address"):
        DeviceConfig.model_validate(_config(datapoints=[first, duplicate_command]))

    overlaps_feedback = {**first, "command_address": "1/2/5"}
    feedback = {
        "id": "feedback",
        "name": "Feedback",
        "entity_type": "binary_sensor",
        "dpt": "1.001",
        "state_address": "1/2/5",
    }
    with pytest.raises(ValidationError, match="must not overlap"):
        DeviceConfig.model_validate(_config(datapoints=[overlaps_feedback, feedback]))
