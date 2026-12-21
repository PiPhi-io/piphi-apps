from __future__ import annotations

import json
import os
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from conftest import load_device
from fastapi import HTTPException
from wled.models import EffectMetadata

from piphi_network_wled import state
from piphi_network_wled.main import app
from piphi_network_wled.schemas import DeviceConfig
from piphi_network_wled.wled_client import SafeWLEDClient

MASTER = "wled-aabbccddeeff"
FIRST = f"{MASTER}-segment-0"
SECOND = f"{MASTER}-segment-1"
TARGET = {"config_id": "lights", "device_id": MASTER, "entity_id": SECOND}
MANIFEST = json.loads((Path(__file__).parents[1] / "manifest.json").read_text())


async def test_core_parses_inventory_and_validates_exact_dispatch(runtime, monkeypatch):
    sibling = Path(__file__).resolve().parents[5] / "PiPhi-Network-Core"
    core = Path(os.environ.get("PIPHI_CORE_ROOT", sibling)) / "src" / "piphi_network_core" / "integrations"
    if not core.exists() and "PIPHI_CORE_ROOT" not in os.environ:
        pytest.skip("Set PIPHI_CORE_ROOT to a Core checkout for the cross-repository contract test")
    monkeypatch.syspath_prepend(str(core.parent))
    client, entry = runtime
    parser = runpy.run_path(str(core / "schema.py"))["RuntimeEntitiesResponse"]

    class Inventory:
        def _entities_endpoint_path(self, integration):
            return "/entities"

        async def _fetch_runtime_entities_response(self, *, http_client, path, **kwargs):
            return parser.model_validate((await http_client.get(path)).json())

    # Isolate Core's transport and unrelated DB-backed redaction imports only.
    monkeypatch.setitem(
        sys.modules,
        "users.dashboards.runtime_entities",
        SimpleNamespace(DashboardRuntimeEntitiesMixin=Inventory),
    )
    monkeypatch.setitem(
        sys.modules,
        "integrations.config_router_command_support",
        SimpleNamespace(dashboard_command_field_is_secret=None, redact_dashboard_command_secrets=None),
    )
    validate = runpy.run_path(str(core / "config_router_command_validation.py"))["validate_dashboard_command"]

    async def check(entity, name, args):
        return await validate(
            integration=SimpleNamespace(manifest=MANIFEST),
            container=None,
            http_client=client,
            session=None,
            config=SimpleNamespace(config_id="lights"),
            device_id=MASTER,
            entity_id=entity,
            command_name=name,
            args=args,
        )

    device = entry["device"]
    effect = device.effects[int(device.state.segments[0].effect_id)]
    object.__setattr__(effect, "metadata", EffectMetadata._deserialize("!,!;!;!;1"))
    for entity, name, args in [
        (MASTER, "refresh", {}),
        (MASTER, "activate_preset", {"preset": next(iter(device.presets))}),
        (SECOND, "set_power", {"on": False}),
        (FIRST, "set_brightness", {"brightness": 0}),
        (FIRST, "set_effect", {"effect": next(iter(device.effects))}),
        (FIRST, "set_palette", {"palette": next(iter(device.palettes))}),
        (FIRST, "set_effect_speed", {"speed": 255}),
        (FIRST, "set_effect_intensity", {"intensity": 12}),
    ]:
        assert (await check(entity, name, args))["id"] == name
    for entity, name, args in [
        (FIRST, "activate_preset", {"preset": 1}),
        (MASTER, "set_color", {"cct": 20}),
        (FIRST, "set_brightness", {"brightness": 256}),
        (FIRST, "set_power", {"on": 1}),
        (FIRST, "set_effect", {"effect": 999999}),
        (FIRST, "set_color", {"cct": 0}),
        (FIRST, "set_color", {"red": 1}),
        (FIRST, "refresh", {"segment_id": 1}),
    ]:
        with pytest.raises(HTTPException) as exc:
            await check(entity, name, args)
        assert exc.value.detail["command_dispatched"] is False
    rgb = {"red": 10, "green": 20, "blue": 30}
    for args in (rgb, {**rgb, "white": 40}, {"cct": 55}):
        if "white" in args:
            entry["client"].devices[entry["host"]] = load_device("cct")
            await state.refresh_entry(entry)
        await check(FIRST, "set_color", args)
        response = await client.post(
            "/command", json={**TARGET, "entity_id": FIRST, "command": "set_color", "args": args}
        )
        assert response.json()["status"] == "success"
    assert entry["client"].calls == [
        ("segment", {"segment_id": 0, "color_primary": (10, 20, 30), "on": True}),
        ("segment", {"segment_id": 0, "color_primary": (10, 20, 30, 40), "on": True}),
        ("segment", {"segment_id": 0, "cct": 55, "on": True}),
    ]
    entry["client"].errors[entry["host"]] = OSError("offline")
    await state.refresh_entry(entry)
    with pytest.raises(HTTPException) as exc:
        await check(FIRST, "set_power", {"on": True})
    assert exc.value.detail["command_dispatched"] is False
    assert (await check(FIRST, "refresh", {}))["id"] == "refresh"


@pytest.fixture
async def runtime(fake_client, monkeypatch):
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://runtime",
        headers={"X-PiPhi-Integration-Token": "test-token"},
    ) as client:
        assert (await client.get("/entities")).json()["entities"] == []
        host = "192.168.1.20"
        fake_client.devices[host] = load_device()
        await state.apply_config(DeviceConfig(id="lights", host=host, poll_interval_seconds=900))
        try:
            yield client, state.registry.get("lights")
        finally:
            await state.remove_config("lights")


async def test_discovered_segment_is_only_write_target_and_disappears_on_refresh(runtime):
    client, entry = runtime
    entities = (await client.get("/entities")).json()["entities"]
    assert [item["id"] for item in entities] == [MASTER, FIRST, SECOND]
    assert all(item["config_id"] == "lights" and item["device_id"] == MASTER for item in entities)
    payload = {"command": "set_power", "target": TARGET, "args": {"on": False}}
    result = await client.post("/command", json=payload)
    assert result.json()["entity_id"] == SECOND
    assert entry["client"].calls == [("segment", {"segment_id": 1, "on": False})]
    del entry["device"].state.segments[1]
    await state.refresh_entry(entry)
    assert [e["id"] for e in (await client.get("/entities")).json()["entities"]] == [MASTER, FIRST]
    result = await client.post("/command", json=payload)
    assert result.status_code == 400 or result.json()["status"] != "success"
    assert len(entry["client"].calls) == 1
    assert MANIFEST["entities"] == []
    assert MANIFEST.get("entity_mode") == "dynamic"


@pytest.mark.parametrize(
    "override",
    [
        {"entity_id": None},
        {"entity_id": ""},
        {"device_id": "other"},
        {"target": {"entity_id": FIRST}},
        {"target": {"config_id": "other"}},
        {"target": {"device_id": "other"}},
        {"target": [FIRST, SECOND]},
        {"args": {"on": True, "segment_id": 0}},
        {"capability": "device.refresh"},
        {"target": {"segment_id": 0}},
        {"segment_id": 0},
        {"params": {"on": True}},
        {"entity_id": ["invalid"]},
        {"device_id": False},
        {"command": "activate_preset", "args": {"preset": 1}},
        {"entity_id": MASTER, "command": "set_effect", "args": {"effect": 0}},
    ],
)
async def test_unsafe_write_never_reaches_device(runtime, override):
    client, entry = runtime
    payload = {**TARGET, "command": "set_power", "args": {"on": False}, **override}
    result = await client.post("/command", json=payload)
    assert entry["client"].calls == []
    assert result.status_code == 400 or result.json()["status"] != "success"


@pytest.mark.parametrize("device", [{}, {"device_id": "   "}])
async def test_explicit_device_required(runtime, device):
    client, entry = runtime
    result = await client.post(
        "/command",
        json={
            "config_id": "lights",
            "entity_id": FIRST,
            **device,
            "command": "set_power",
            "args": {"on": True},
        },
    )
    assert result.status_code == 400
    assert entry["client"].calls == []


@pytest.mark.parametrize(
    "failure", ["offline", "wrong_mac", "lease_changed_before_write", "same_host_config"]
)
async def test_unavailable_requires_identity_reconciliation(runtime, failure):
    client, entry = runtime
    fake = entry["client"]
    if failure == "offline":
        fake.errors[entry["host"]] = OSError("offline")
    else:
        replacement = load_device()
        replacement.info.mac_address = "112233445566"
        fake.devices[entry["host"]] = replacement
    payload = {**TARGET, "command": "set_power", "args": {"on": False}}
    if failure == "same_host_config":
        with pytest.raises(ValueError, match="identity"):
            await state.apply_config(DeviceConfig(id="lights", host=entry["host"]))
    elif failure == "lease_changed_before_write":
        result = await client.post("/command", json=payload)
        assert fake.calls == []
        assert result.json()["status"] != "success"
    else:
        await state.refresh_entry(entry)
    for entity in (await client.get("/entities")).json()["entities"]:
        assert [c["id"] for c in entity["available_commands"]] == ["refresh"]
        assert set(entity["capabilities"]) & MANIFEST["commands"].keys() == {"refresh"}
    fake.errors.clear()
    fake.devices[entry["host"]] = load_device()
    for target in (MASTER, SECOND):
        result = await client.post("/command", json={**payload, "entity_id": target})
        assert result.json()["status"] != "success"
    assert fake.calls == []
    await state.refresh_entry(entry)
    assert (await client.post("/command", json=payload)).json()["status"] == "success"
    assert fake.calls == [("segment", {"segment_id": 1, "on": False})]


async def test_stale_snapshot_cannot_confirm_write(runtime, monkeypatch):
    _, entry = runtime
    fake = entry["client"]

    async def lose_lease(segment_id, **kwargs):
        fake.errors[entry["host"]] = OSError("lost lease")

    monkeypatch.setattr(fake, "segment", lose_lease)
    on = entry["device"].state.segments[0].on
    with pytest.raises(RuntimeError, match="postcondition"):
        await state.execute_command(entry, FIRST, "set_power", {"on": on})
    assert entry["status"] == "unavailable"


async def test_writes_keep_the_address_used_for_identity_check(monkeypatch, fake_client):
    addresses = iter(["192.168.1.20", "192.168.1.21"])

    async def resolve(host):
        return {next(addresses, "192.168.1.21")}

    upstream = {}

    def connect(address, **kwargs):
        upstream[address] = fake_client(address)
        return upstream[address]

    monkeypatch.setattr("piphi_network_wled.wled_client.WLED", connect)
    client = SafeWLEDClient("lamp.local", resolver=resolve)
    await client.update()
    await client.segment(1, on=True)
    await client.master(on=False)
    await client.preset(1)
    assert list(upstream) == ["192.168.1.20"]
    assert [call[0] for call in upstream["192.168.1.20"].calls] == ["segment", "master", "preset"]


async def test_websocket_cannot_reenable_writes_after_wrong_mac(runtime, monkeypatch):
    client, entry = runtime
    original = load_device("rgb_websocket")
    entry["device"] = original
    wrong = load_device()
    wrong.info.mac_address = "112233445566"

    async def listen(receive):
        receive(wrong)
        receive(original)
        assert entry["status"] == "unavailable"
        entities = (await client.get("/entities")).json()["entities"]
        assert all([c["id"] for c in item["available_commands"]] == ["refresh"] for item in entities)
        raise StopAsyncIteration

    monkeypatch.setattr(entry["client"], "listen", listen)
    with pytest.raises(StopAsyncIteration):
        await state._websocket_loop(entry)
    await state.refresh_entry(entry)
    assert entry["status"] == "available"


async def test_no_catalog_means_no_selector(runtime):
    client, entry = runtime
    device = entry["device"]
    device.effects.clear()
    device.presets.clear()
    master, first, _ = (await client.get("/entities")).json()["entities"]
    assert "activate_preset" not in master["capabilities"]
    assert "set_effect" not in first["capabilities"]
    assert "set_effect" not in {cmd["id"] for cmd in first["available_commands"]}


async def test_command_schemas_follow_segment_outputs_and_effect_controls(runtime):
    client, entry = runtime
    device = entry["device"]
    effect = device.effects[int(device.state.segments[0].effect_id)]
    object.__setattr__(effect, "metadata", EffectMetadata._deserialize("!,!;!;!;1"))
    body = (await client.get("/entities")).json()
    master, first, _ = body["entities"]
    schemas = {name: cmd["args_schema"] for name, cmd in body["commands"].items()}
    assert body["commands"] == MANIFEST["commands"]
    assert {cmd["id"] for cmd in master["available_commands"]} == {
        "refresh",
        "set_power",
        "set_brightness",
        "activate_preset",
    }
    assert {cmd["id"] for cmd in first["available_commands"]} == set(schemas) - {"activate_preset"}
    for entity in (master, first):
        for cmd in entity["available_commands"]:
            schema = cmd["args_schema"]
            if cmd["id"] == "set_color":
                assert set(schema) == {"red", "green", "blue"}
                assert all(field["required"] for field in schema.values())
            elif cmd["id"] not in ("activate_preset", "set_effect", "set_palette"):
                assert schema == schemas[cmd["id"]]
    assert schemas["refresh"] == {}
    assert schemas["set_power"]["on"] == {"type": "boolean", "required": True}
    for field in ("brightness", "speed", "intensity", "effect", "palette", "preset"):
        name = {
            "speed": "set_effect_speed",
            "intensity": "set_effect_intensity",
            "preset": "activate_preset",
        }.get(field, f"set_{field}")
        prop = schemas[name][field]
        assert prop["required"] is True
        if field in ("brightness", "speed", "intensity"):
            assert prop == {"type": "integer", "minimum": 0, "maximum": 255, "required": True}
        else:
            assert prop["type"] == "integer"
    entry["client"].devices[entry["host"]] = load_device("cct")
    await state.refresh_entry(entry)
    child = (await client.get("/entities")).json()["entities"][1]
    color = next(cmd["args_schema"] for cmd in child["available_commands"] if cmd["id"] == "set_color")
    assert color == schemas["set_color"]
    assert set(color) == {"red", "green", "blue", "white", "cct"}
    for prop in color.values():
        assert prop == {"type": "integer", "minimum": 0, "maximum": 255, "required": False}


@pytest.mark.parametrize(
    "args",
    [
        {"rgb": [1, 2, 3, 4]},
        {"rgbw": [1, 2, 3]},
        {"rgb": [1, 2, 3], "cct": 10},
        {},
        {"red": 1},
        {"white": 2},
        {"red": 1, "green": 2, "blue": 3, "cct": 10},
        {"red": 1, "green": 2, "blue": True},
    ],
)
async def test_ambiguous_color_rejected_before_write(runtime, args):
    _, entry = runtime
    entry["client"].devices[entry["host"]] = load_device("cct")
    await state.refresh_entry(entry)
    with pytest.raises(ValueError):
        await state.execute_command(entry, FIRST, "set_color", args)
    assert entry["client"].calls == []
