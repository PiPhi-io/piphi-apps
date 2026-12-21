import json
from pathlib import Path

import httpx
import pytest

from piphi_network_android_tv.main import app
from piphi_network_android_tv.state import registry


@pytest.mark.anyio
async def test_controls_are_opt_in_per_transport_and_revocable(monkeypatch):
    monkeypatch.setattr(registry, "entries", {})
    headers = {"X-Container-Id": "test-container", "X-PiPhi-Integration-Token": "test-token"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers
    ) as client:
        assert (await client.get("/entities")).json()["entities"] == []
        for name, transport, enabled in [
            ("off", "remote_v2", False), ("invalid", "adb", "true"),
            ("unknown", "other", True), ("remote", "remote_v2", True), ("adb", "adb", True),
        ]:
            registry.entries[name] = {
                "config_id": name, "device_id": f"tv-{name}", "transport": transport,
                "config": {"enable_controls": enabled},
            }
        inventory = (await client.get("/entities")).json()
        assert len(inventory["entities"]) == 5
        for entity in inventory["entities"]:
            name = entity["config_id"]
            assert entity["id"] == entity["device_id"] == f"tv-{name}"
            commands = {item["id"]: item for item in entity["available_commands"]}
            expected = {"refresh", "send_key"} if name in {"remote", "adb"} else {"refresh"}
            assert set(commands) == set(entity["capabilities"]) & set(inventory["commands"]) == expected
            assert commands["refresh"]["args_schema"] == {}
            if "send_key" in expected:
                schema = commands["send_key"]["args_schema"]
                assert set(schema) == {"key"}
                assert schema["key"]["required"] is True
                assert schema["key"]["type"] == "string"
                keys = schema["key"]["enum"]
                assert "HOME" in keys and "SHELL" not in keys
                assert ("POWER" in keys) == (name == "remote")
        registry.entries["remote"]["config"].clear()
        updated = (await client.get("/entities")).json()["entities"]
        remote = next(item for item in updated if item["config_id"] == "remote")
        assert "send_key" not in remote["capabilities"]
        assert [cmd["id"] for cmd in remote["available_commands"]] == ["refresh"]


def test_dynamic_manifest_declares_only_verified_actions():
    manifest = json.loads((Path(__file__).parents[1] / "manifest.json").read_text())
    assert manifest.get("entity_mode") == "dynamic"
    assert manifest["entities"] == []
    actions = {k for k, v in manifest["capabilities"].items() if v["kind"] == "action"}
    assert set(manifest["commands"]) == actions == {"refresh", "send_key"}


@pytest.mark.anyio
@pytest.mark.parametrize("command", ["refresh", "send_key"])
async def test_exact_tv_target_is_checked_before_dispatch_and_replay(monkeypatch, command):
    from unittest.mock import AsyncMock

    from piphi_network_android_tv import state

    ids = {"config_id": "living", "device_id": "tv-1", "entity_id": "tv-1"}
    monkeypatch.setattr(registry, "entries", {
        "living": {"config_id": "living", "device_id": "tv-1", "transport": "remote_v2",
                   "config": {"enable_controls": True}},
        "office": {"config_id": "office", "device_id": "tv-2"},
    })
    provider = AsyncMock(return_value={})
    monkeypatch.setattr(state.android_tv_service, command, provider)
    headers = {"X-Container-Id": "test-container", "X-PiPhi-Integration-Token": "test-token"}
    body = {"command": command, "args": {"key": "HOME"} if command == "send_key" else {}}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers
    ) as client:
        for field, other in {"config_id": "office", "device_id": "tv-2", "entity_id": "tv-2"}.items():
            for bad in [
                {k: v for k, v in ids.items() if k != field},
                {**ids, field: other}, {"target": {**ids, field: other}},
                {**ids, "target": {field: other}}, {"target": ids, field: other},
                {**ids, "target": {field: None}}, {**ids, field: " "},
            ]:
                response = await client.post("/command", json={**body, **bad})
                provider.assert_not_awaited()
                assert response.status_code == 400
        for exact in [ids, {"target": ids}, {**ids, "target": ids}]:
            response = await client.post("/command", json={**body, **exact})
            assert response.json()["status"] == "success"
        assert provider.await_count == 3
        keyed = {**body, **ids, "idempotency_key": f"fixture-{command}"}
        assert (await client.post("/command", json=keyed)).json()["status"] == "success"
        registry.entries["living"]["device_id"] = "tv-replaced"
        assert (await client.post("/command", json=keyed)).status_code == 400
        assert provider.await_count == 4
