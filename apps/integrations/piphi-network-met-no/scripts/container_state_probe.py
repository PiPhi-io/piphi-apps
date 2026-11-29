#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from piphi_network_met_no import state
from piphi_network_met_no.provider import FetchResult, ProviderError
from piphi_network_met_no.schemas import DeviceConfig


async def probe(fixture_path: Path, evidence_path: Path) -> None:
    payload = json.loads(fixture_path.read_text())
    clock = [datetime(2026, 3, 29, 1, 30, tzinfo=UTC)]
    phase = ["initial"]

    async def fetch(**_kwargs):
        if phase[0] == "failure":
            raise ProviderError("server_error", 503)
        return FetchResult(
            payload,
            '"qualification-v1"',
            "Sun, 29 Mar 2026 01:00:00 GMT",
            clock[0] + timedelta(hours=3),
        )

    state.UTC_NOW = lambda: clock[0]
    state.provider.fetch = fetch
    state._schedule_telemetry = lambda _entry, _state: None
    await state.apply_config(
        DeviceConfig(
            id="qualification-home",
            latitude=59.9139,
            longitude=10.7522,
            elevation_m=23,
            timezone="Europe/Oslo",
        )
    )
    entry = state.registry.get("qualification-home")
    initial = state._state_for("qualification-home")
    phase[0] = "failure"
    clock[0] = datetime.fromisoformat(entry["next_fetch_at"])
    stale = await state.refresh_entry(entry)
    phase[0] = "recovery"
    clock[0] = datetime.fromisoformat(entry["next_fetch_at"])
    recovered = await state.refresh_entry(entry)
    assert initial["connected"] is True and initial["data_stale"] is False
    assert stale["connected"] is False and stale["data_stale"] is True
    assert stale["stale_reason"] == "server_error" and stale["provider_status"] == 503
    assert recovered["connected"] is True and recovered["data_stale"] is False
    assert recovered["source_updated_at"] == initial["source_updated_at"]
    evidence_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "network_mode": "none",
                "initial": {"connected": True, "data_stale": False},
                "failure": {"connected": False, "data_stale": True, "reason": "server_error", "status": 503},
                "recovery": {"connected": True, "data_stale": False},
                "cache": {"etag": entry["cache"]["etag"], "persisted": True},
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    asyncio.run(probe(Path(sys.argv[1]), Path(sys.argv[2])))
