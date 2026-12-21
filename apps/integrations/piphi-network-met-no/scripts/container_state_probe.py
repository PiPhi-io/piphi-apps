#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from piphi_network_met_no import state
from piphi_network_met_no.main import app
from piphi_network_met_no.provider import FetchResult, ProviderError
from piphi_network_met_no.schemas import DeviceConfig


async def check_refresh(replacement: bool) -> None:
    headers = {"X-PiPhi-Integration-Token": "qualification", "X-Container-Id": "qualification", "X-PiPhi-Idempotency-Key": "forecast-replay-1"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/command", headers=headers, json={
            "contract_version": "automation.runtime.command.v1", "command": "refresh",
            "config_id": "qualification-home", "params": {},
        })
    response.raise_for_status()
    result = response.json()
    assert result["status"] == "success" and result["replayed"] is replacement
    assert result["result"]["state"]["data_stale"] is False
    assert Path(os.environ["PIPHI_AUTOMATION_LEDGER_PATH"]).stat().st_uid == 10001


async def probe(fixture_path: Path, evidence_path: Path, replacement: bool) -> None:
    directory = evidence_path.parent.stat()
    assert directory.st_uid == os.getuid() == 10001 and directory.st_mode & 0o777 == 0o700
    if replacement:
        assert state.restore_persisted_state() == 1
        assert state._state_for("qualification-home")["stale_reason"] == "restored_last_good"
        async def unexpected_fetch(**_kwargs):
            raise AssertionError("replayed refresh must not contact the provider")
        state.provider.fetch = unexpected_fetch
        await check_refresh(True)
        assert state._state_for("qualification-home")["stale_reason"] == "restored_last_good"
        return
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
    await check_refresh(False)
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
    asyncio.run(probe(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:] == ["replacement"]))
