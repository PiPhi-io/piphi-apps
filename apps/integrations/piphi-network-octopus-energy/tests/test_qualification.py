import runpy
from pathlib import Path

import httpx
import pytest

from piphi_network_octopus_energy import main, state
from piphi_network_octopus_energy.schemas import DeviceConfig


@pytest.mark.anyio
async def test_image_command_is_untouched_and_peer_exercises_http_client(monkeypatch):
    script = Path(__file__).parents[1] / "scripts/qualify_release_image.py"
    start = runpy.run_path(str(script))["start"]
    commands = []
    monkeypatch.setitem(start.__globals__, "run", lambda *args: commands.append(args))
    start("candidate", "clean", "clean-data")
    assert commands[0][-1] == "candidate"
    assert "PIPHI_OCTOPUS_FAKE_API" not in " ".join(commands[0])
    start("candidate", "peer", "peer-data", peer=True)
    for command in commands:
        assert command[command.index("--network") + 1] == "none"
        assert "--read-only" in command
    assert commands[1][-4:-1] == ("candidate", "python", "-c")
    monkeypatch.setattr(main, "main", lambda: None)
    monkeypatch.setattr(state, "fetch_rates", state.fetch_rates)
    exec(commands[1][-1], {"__name__": "__main__"})
    config = DeviceConfig(id="test", product_code="AGILE-FLEX-22-11-25",
                          tariff_code="E-1R-AGILE-FLEX-22-11-25-A")
    rates = await state._fetch(config, state.UTC_NOW())
    assert (rates.current_p_kwh, rates.next_p_kwh) == (12.5, 18.25)
    state._store().path.touch()
    exec(commands[1][-1], {"__name__": "__main__"})
    with pytest.raises(httpx.HTTPStatusError):
        await state._fetch(config, state.UTC_NOW())
