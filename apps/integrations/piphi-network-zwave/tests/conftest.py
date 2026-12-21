from __future__ import annotations

import hashlib
import os
from typing import Any

import pytest

os.environ.setdefault(
    "PIPHI_AUTOMATION_LEDGER_PATH",
    "/tmp/opencode/piphi-network-zwave-tests.sqlite3",
)
os.environ.setdefault(
    "PIPHI_ZWAVE_CONFIG_STORE_PATH",
    "/tmp/opencode/piphi-network-zwave-controller-configs.json",
)

from piphi_network_zwave import state


def peer_hash(*parts):
    return hashlib.sha256(b"\0".join(str(p).encode() for p in parts)).hexdigest()


NODE_2_HASH = peer_hash("b" * 64, 2, 900, "undefined", "undefined")
NODE_5_HASH = peer_hash("b" * 64, 5, "undefined", "undefined", "undefined")


class FakeSidecarClient:
    commands: list[dict[str, Any]] = []
    snapshot_calls = 0

    @classmethod
    def reset(cls) -> None:
        cls.commands = []
        cls.snapshot_calls = 0

    async def snapshot(self) -> dict[str, Any]:
        type(self).snapshot_calls += 1
        switch_value = next(
            (
                call["params"]["value"]
                for call in reversed(type(self).commands)
                if call["command"] == "set_value"
            ),
            False,
        )
        return {
            "schema_version": "piphi.zwave.snapshot.v1",
            "generated_at": "2026-11-13T20:00:00Z",
            "config_id": "sidecar-controller",
            "stream_id": "stream-test-1",
            "latest_sequence": 4,
            "dropped_event_count": 0,
            "controller": {
                "lifecycle": "ready",
                "driverReady": True,
                "networkIdentityHash": "a" * 64,
                "controllerIdentityHash": "b" * 64,
            },
            "nodes": [
                {
                    "node_id": 2,
                    "identity_hash": NODE_2_HASH,
                    "name": "Kitchen plug",
                    "status": "alive",
                    "ready": True,
                    "manufacturer_id": 900,
                    "values": [
                        {
                            "id": {
                                "command_class": 37,
                                "endpoint": 0,
                                "property": "currentValue",
                            },
                            "identity_hash": peer_hash(NODE_2_HASH, 37, 0, "currentValue", ""),
                            "label": "Current value",
                            "value": False,
                            "metadata": {
                                "type": "boolean",
                                "readable": True,
                                "writeable": False,
                                "stateful": True,
                            },
                        },
                        {
                            "id": {
                                "command_class": 37,
                                "endpoint": 0,
                                "property": "targetValue",
                            },
                            "identity_hash": peer_hash(NODE_2_HASH, 37, 0, "targetValue", ""),
                            "label": "Target value",
                            "value": switch_value,
                            "metadata": {
                                "type": "boolean",
                                "readable": True,
                                "writeable": True,
                                "stateful": True,
                            },
                        },
                        {
                            "id": {
                                "command_class": 50,
                                "endpoint": 0,
                                "property": "value",
                                "property_key": 65537,
                            },
                            "identity_hash": peer_hash(NODE_2_HASH, 50, 0, "value", 65537),
                            "label": "Power",
                            "value": 46.7,
                            "metadata": {
                                "type": "number",
                                "readable": True,
                                "writeable": False,
                                "stateful": True,
                                "unit": "W",
                            },
                        },
                    ],
                },
                {
                    "node_id": 5,
                    "identity_hash": NODE_5_HASH,
                    "name": "Hall sensor",
                    "status": "asleep",
                    "ready": True,
                    "values": [
                        {
                            "id": {
                                "command_class": 49,
                                "endpoint": 0,
                                "property": "Air temperature",
                                "property_key": 1,
                            },
                            "identity_hash": peer_hash(NODE_5_HASH, 49, 0, "Air temperature", 1),
                            "property_name": "Air temperature",
                            "label": "Air temperature",
                            "value": 22.1,
                            "metadata": {
                                "type": "number",
                                "readable": True,
                                "writeable": False,
                                "stateful": True,
                                "unit": "°C",
                            },
                        },
                        {
                            "id": {
                                "command_class": 128,
                                "endpoint": 0,
                                "property": "level",
                            },
                            "identity_hash": peer_hash(NODE_5_HASH, 128, 0, "level", ""),
                            "label": "Battery level",
                            "value": 87,
                            "metadata": {
                                "type": "number",
                                "readable": True,
                                "writeable": False,
                                "stateful": True,
                                "unit": "%",
                                "min": 0,
                                "max": 100,
                            },
                        },
                    ],
                },
            ],
        }

    async def events(self, *, after: int, limit: int = 500) -> dict[str, Any]:
        return {
            "events": [],
            "next_cursor": after,
            "first_sequence": 1,
            "latest_sequence": 4,
            "stream_id": "stream-test-1",
            "gap": False,
            "dropped": 0,
        }

    async def command(
        self,
        *,
        config_id: str,
        command: str,
        params: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        call = {
            "config_id": config_id,
            "command": command,
            "params": params or {},
            "idempotency_key": idempotency_key,
        }
        type(self).commands.append(call)
        return {"ok": True, **call}


@pytest.fixture(autouse=True)
def fake_sidecar(monkeypatch: pytest.MonkeyPatch, tmp_path, tmp_path_factory):
    monkeypatch.setattr(state.automations, "idempotency_store",
                        state.SQLiteAutomationIdempotencyStore(tmp_path_factory.mktemp("ledger") / "actions.sqlite3"))
    monkeypatch.setattr(state, "CONFIG_STORE_PATH", tmp_path / "controllers.json")
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "owner-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "owner-token")
    FakeSidecarClient.reset()
    monkeypatch.setattr(state, "client_factory", FakeSidecarClient)
    yield FakeSidecarClient


@pytest.fixture
def core_headers():
    return {"X-Container-Id": "owner-container", "X-PiPhi-Integration-Token": "owner-token"}
