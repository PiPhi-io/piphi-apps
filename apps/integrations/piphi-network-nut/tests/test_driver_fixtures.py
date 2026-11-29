from __future__ import annotations

import json
from pathlib import Path

import pytest

from fake_upsd import FakeUpsd
from piphi_network_nut.normalization import normalize_variables
from piphi_network_nut.protocol import AsyncNUTClient
from piphi_network_nut.schemas import DeviceConfig


FIXTURES = Path(__file__).parent / "fixtures" / "upsd"


@pytest.mark.asyncio
@pytest.mark.parametrize("fixture_path", sorted(FIXTURES.glob("*.json")), ids=lambda path: path.stem)
async def test_common_driver_and_protocol_fixtures(fixture_path: Path) -> None:
    fixture = json.loads(fixture_path.read_text())
    server = FakeUpsd.from_fixture(fixture_path)
    policy = "preferred" if fixture["protocol_variant"] == "legacy-crlf" else "disabled"
    async with server.running() as port:
        snapshot = await AsyncNUTClient(
            DeviceConfig(id=fixture["driver"], host="127.0.0.1", port=port, tls_policy=policy),
            timeout=1,
        ).read()

    assert set(snapshot.upses) == set(fixture["upses"])
    assert snapshot.tls_active is False
    for name, expected in fixture["upses"].items():
        assert snapshot.upses[name] == expected["description"]
        assert snapshot.variables[name] == expected["variables"]
        state, _units, _cleaned = normalize_variables(snapshot.variables[name])
        if "ups.status" in expected["variables"]:
            assert state["status_raw"] == expected["variables"]["ups.status"]
    assert all(not command.startswith(("SET", "INSTCMD", "FSD", "LOGIN")) for command in server.commands)


@pytest.mark.asyncio
async def test_fake_upsd_disconnect_is_reported_without_mutating_commands() -> None:
    server = FakeUpsd({"ups": {"ups.status": "OL"}}, disconnect_after_commands=1)
    async with server.running() as port:
        with pytest.raises(Exception, match="connection closed"):
            await AsyncNUTClient(
                DeviceConfig(id="disconnect", host="127.0.0.1", port=port, tls_policy="disabled"),
                timeout=1,
            ).read()
    assert server.commands == ["LIST UPS", "LIST VAR ups"]
