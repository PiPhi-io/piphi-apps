import json
from pathlib import Path

import httpx
import pytest
from fakes import FakeTapoClient, camera_snapshot

from piphi_network_tapo_cameras.main import app
from piphi_network_tapo_cameras.schemas import DeviceConfig
from piphi_network_tapo_cameras.state import apply_config, runtime_data


@pytest.mark.anyio
@pytest.mark.parametrize("privacy,signal", [(None, None), (False, None), (None, -51), (True, -51)])
async def test_camera_only_offers_observed_sensors_and_read_only_refresh(privacy, signal):
    async def connect(**kwargs):
        return FakeTapoClient(camera_snapshot(privacy_mode=privacy, signal_strength=signal))

    runtime_data.connector = connect
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"X-Container-Id": "owned", "X-PiPhi-Integration-Token": "test-token"}) as client:
        assert (await client.get("/entities")).json()["entities"] == []
        await apply_config(DeviceConfig(
            id="front", host="192.0.2.10", username="fixture@example.invalid", password="fixture"
        ))
        inventory = (await client.get("/entities")).json()
        camera, = inventory["entities"]
        assert camera["id"] == camera["device_id"]
        assert camera["config_id"] == "front"
        expected = {"connected", "available", "stale", "refresh"}
        if privacy is not None:
            expected.update({"privacy_mode", "camera_enabled"})
        if signal is not None:
            expected.add("signal_strength")
        assert set(camera["capabilities"]) == expected
        assert [item["id"] for item in camera["available_commands"]] == ["refresh"]
        assert camera["available_commands"][0]["args_schema"] == {}
        assert inventory["capabilities"]["refresh"]["read_only"] is True


def test_dynamic_manifest_declares_no_camera_controls():
    manifest = json.loads((Path(__file__).parents[1] / "manifest.json").read_text())
    assert manifest.get("entity_mode") == "dynamic"
    assert manifest["entities"] == []
    actions = {k for k, v in manifest["capabilities"].items() if v["kind"] == "action"}
    assert set(manifest["commands"]) == actions == {"refresh"}


@pytest.mark.anyio
async def test_refresh_rejects_wrong_or_ambiguous_camera_before_polling():
    camera = FakeTapoClient(camera_snapshot())

    async def connect(**kwargs):
        return camera

    runtime_data.connector = connect
    await apply_config(DeviceConfig(
        id="front", host="192.0.2.10", username="fixture@example.invalid", password="fixture"
    ))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"X-Container-Id": "owned", "X-PiPhi-Integration-Token": "test-token"}) as client:
        entity, = (await client.get("/entities")).json()["entities"]
        ids = {"config_id": "front", "device_id": entity["device_id"], "entity_id": entity["id"]}
        before = camera.refresh_count
        for field in ("entity_id", "device_id", "config_id"):
            for bad in [
                {**ids, field: "other"}, {"target": {**ids, field: "other"}},
                {**ids, "target": {field: "other"}}, {"target": ids, field: "other"},
                {k: v for k, v in ids.items() if k != field},
                {**ids, "target": {field: None}}, {**ids, field: " "},
            ]:
                denied = await client.post("/command", json={"command": "refresh", **bad})
                assert camera.refresh_count == before
                assert denied.status_code == 400
        core = {"target": {"config_id": "front", "device_id": ids["device_id"]},
                "device_id": ids["device_id"], "entity_id": ids["entity_id"]}
        for exact in [core, ids, {"target": ids}, {**ids, "target": ids}]:
            response = await client.post("/command", json={"command": "refresh", **exact})
            assert response.json()["status"] == "success"
        assert camera.refresh_count == before + 4
