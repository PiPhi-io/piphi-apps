"""Run in two independent, network-disabled containers sharing only /data."""
import asyncio
import json
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock

from piphi_network_nut import service, state
from piphi_network_nut.protocol import NUTServerSnapshot
from piphi_network_nut.schemas import DeviceConfig


async def probe(replacement: bool) -> None:
    store = state.nut_service.store
    directory = store.path.parent.stat()
    assert directory.st_uid == os.getuid() == 65532 and directory.st_mode & 0o777 == 0o700
    if replacement:
        saved = store.load()["rack"]
        assert saved["last_good"]["rack-a"]["battery_charge_percent"] == 96
        assert saved["baseline"]["rack-a"]["on_battery"] is False
    else:
        assert not store.path.exists()

    upses = json.loads(Path("/qualification/ups.json").read_text())["upses"]
    if replacement:
        upses["rack-a"]["variables"]["ups.status"] = "OB"
    client = AsyncMock()
    client.read.return_value = NUTServerSnapshot(
        {name: ups["description"] for name, ups in upses.items()},
        {name: ups["variables"] for name, ups in upses.items()}, True,
    )
    events = []
    service.schedule_event_delivery = lambda **kw: events.append(kw["event_type"])
    service.schedule_telemetry_delivery = lambda **kw: None
    state.nut_service.client_factory = lambda _: client
    try:
        await state.apply_config(DeviceConfig(id="rack", config_id="rack", container_id="nut-release", host="upsd.lan"))
        await state.nut_service.refresh("rack")
        assert events == (["ups.on_battery"] if replacement else [])
        assert store.load()["rack"]["baseline"]["rack-a"]["on_battery"] is replacement
        assert store.path.stat().st_mode & 0o777 == 0o600
    finally:
        await state.nut_service.close()


if __name__ == "__main__":
    asyncio.run(probe(sys.argv[1] == "replacement"))
