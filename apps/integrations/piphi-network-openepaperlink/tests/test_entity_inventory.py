import json
from pathlib import Path

import httpx
import pytest

from piphi_network_openepaperlink import state
from piphi_network_openepaperlink.ap import AccessPointSnapshot, TagObservation
from piphi_network_openepaperlink.main import app


@pytest.mark.anyio
async def test_tags_never_inherit_ap_refresh(monkeypatch):
    calls = []

    async def fetch(_host):
        calls.append(_host)
        return AccessPointSnapshot((TagObservation("0011223344556677", 1),))

    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "fixture")
    monkeypatch.setattr(state, "snapshot_fetcher", fetch)
    monkeypatch.setattr(state, "state_saver", lambda records: None)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kwargs: None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
        headers={"X-PiPhi-Integration-Token": "fixture", "X-Container-Id": "oepl-container"},
    ) as client:
        assert (await client.get("/entities")).json()["entities"] == []
        response = await client.post("/config", json={"id": "ap", "host": "192.168.1.25"})
        assert response.status_code == 200
        inventory = (await client.get("/entities")).json()
        ap, tag = inventory["entities"]
        assert tag["parent_device_id"] == ap["device_id"] == ap["id"]
        assert tag["config_id"] == ap["config_id"] == "ap"
        assert tag["id"] == tag["device_id"] != ap["id"]
        assert tag["capabilities"] == tag["available_commands"] == []
        ids = {"config_id": "ap", "device_id": ap["device_id"], "entity_id": ap["id"]}
        body = {"command": "refresh", "capability": "device.refresh"}
        calls.clear()
        for field, other in {"entity_id": tag["id"], "device_id": tag["id"], "config_id": "other"}.items():
            for bad in [
                {**ids, field: other}, {"target": {**ids, field: other}},
                {**ids, "target": {field: other}}, {"target": ids, field: other},
                {k: v for k, v in ids.items() if k != field},
                {**ids, "target": {field: None}}, {**ids, field: " "},
            ]:
                denied = await client.post("/command", json={**body, **bad})
                assert not calls
                assert denied.status_code == 400
        core = {"target": {"config_id": "ap", "device_id": ap["id"]},
                "device_id": ap["id"], "entity_id": ap["id"]}
        for exact in [core, ids, {"target": ids}, {**ids, "target": ids}]:
            response = await client.post("/command", json={**body, **exact})
            assert response.json()["status"] == "success"
        assert len(calls) == 4
        assert "refresh" in ap["capabilities"]
        assert [item["id"] for item in ap["available_commands"]] == ["refresh"]
        assert ap["available_commands"][0]["args_schema"] == {}
        assert (await client.post("/deconfigure/ap")).status_code == 200
        assert (await client.get("/entities")).json()["entities"] == []


def test_dynamic_manifest_declares_only_ap_refresh():
    manifest = json.loads((Path(__file__).parents[1] / "manifest.json").read_text())
    assert manifest.get("entity_mode") == "dynamic"
    assert manifest["entities"] == []
    actions = {k for k, v in manifest["capabilities"].items() if v["kind"] == "action"}
    assert set(manifest["commands"]) == actions == {"refresh"}
