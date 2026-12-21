"""Offline transport tests using the locked WLED payload builders and parser."""

import asyncio
import json
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest
from conftest import FIXTURES
from wled import WLEDError

from piphi_network_wled.wled_client import SafeWLEDClient


@pytest.fixture
async def wire(monkeypatch):
    raw = json.loads((FIXTURES / "rgb.json").read_text())
    raw["info"]["ws"] = 1
    bus = SimpleNamespace(raw=raw, calls=[], status=200, echo=deepcopy(raw["state"]) | {"on": False})
    bus.presets = json.loads((FIXTURES / "presets.json").read_text())
    bus.fail_path = None

    @asynccontextmanager
    async def request(session, method, url, **kwargs):
        assert not session.trust_env and kwargs.get("proxy") is None
        assert url.host == bus.client.resolved_address and url.port == 80
        body = kwargs.get("json") or json.loads(kwargs.get("data") or "null")
        bus.calls.append((method, url.path, body, kwargs.get("allow_redirects", True)))
        if url.path == bus.fail_path:
            raise aiohttp.ServerDisconnectedError()
        if method == "POST":
            if bus.status == "lost":
                raise aiohttp.ServerDisconnectedError()
            result = bus.echo
        else:
            result = {
                "/json": bus.raw,
                "/json/si": bus.raw,
                "/presets.json": bus.presets,
                "/json/effects": raw["effects"],
                "/json/palettes": raw["palettes"],
                "/json/fxdata": [],
                "/json/cfg": {},
            }[url.path]
        yield SimpleNamespace(
            status=bus.status,
            headers={"Content-Type": "application/json"},
            read=AsyncMock(return_value=json.dumps(result).encode()),
        )

    monkeypatch.setattr(aiohttp.ClientSession, "request", request)
    monkeypatch.setattr(aiohttp.ClientSession, "_request", AsyncMock(side_effect=AssertionError("network")))
    resolver = AsyncMock(return_value={"192.168.1.20"})
    bus.client = SafeWLEDClient("lamp.local", resolver=resolver)
    try:
        yield bus
    finally:
        await bus.client.close()


async def test_same_version_reuses_presets_but_never_power(wire):
    initial = await wire.client.update()
    assert initial.presets[1].name == "My Preset"
    initial.presets.clear()
    wire.calls.clear()
    wire.fail_path = "/presets.json"
    wire.raw["state"]["on"] = False
    wire.raw["state"]["seg"][0]["on"] = False
    fresh = await wire.client.update()
    assert wire.calls == [("GET", "/json/si", None, False)]
    assert fresh.presets[1].name == "My Preset"
    assert not fresh.state.on and not fresh.state.segments[0].on
    assert wire.client.last_observation == wire.raw
    wire.fail_path = None
    wire.raw["info"]["fs"]["pmt"] += 1
    wire.presets["1"]["n"] = "Edited"
    assert (await wire.client.update()).presets[1].name == "Edited"


async def test_same_address_and_versions_cannot_share_enrichment_across_macs(wire):
    first = await wire.client.update()
    assert first.effects[0].name == "Solid"
    for mac, name in [("112233445566", "Foreign"), ("aabbccddeeff", "Returned")]:
        wire.raw["info"]["mac"] = mac
        wire.raw["effects"][0] = name
        wire.presets["1"]["n"] = name
        fresh = await wire.client.update()
        assert fresh.effects[0].name == fresh.presets[1].name == name


async def test_failed_catalog_refresh_cannot_poison_accepted_cache(wire):
    await wire.client.update()
    wire.raw["info"]["fxcount"] += 1
    wire.raw["info"]["fs"]["pmt"] += 1
    wire.presets["1"]["n"] = "Unaccepted"
    wire.raw["effects"][0] = "Unaccepted"
    wire.fail_path = "/json/palettes"
    with pytest.raises(WLEDError):
        await wire.client.update()
    assert wire.client.last_observation is None
    wire.raw["info"]["fxcount"] -= 1
    wire.raw["info"]["fs"]["pmt"] -= 1
    wire.calls.clear()
    recovered = await wire.client.update()
    assert recovered.effects[0].name == "Solid"
    assert recovered.presets[1].name == "My Preset"
    assert wire.calls == [("GET", "/json/si", None, False)]


@pytest.mark.parametrize("status", ["lost", 503, 307, 200])
@pytest.mark.parametrize(
    ("method", "args", "payload"),
    [
        ("master", {"on": False}, {"on": False}),
        ("segment", {"segment_id": 0, "on": False}, {"seg": [{"id": 0, "on": False}]}),
        ("preset", {"preset": 4}, {"ps": 4}),
    ],
)
async def test_single_pinned_post_even_when_reply_is_lost(wire, status, method, args, payload):
    client = wire.client
    before = await client.update()
    wire.calls.clear()
    wire.status = status
    client.resolver.return_value = {"192.168.1.21"}
    write = getattr(client, method)
    if status == 200:
        await write(**args)
    else:
        with pytest.raises(WLEDError):
            await write(**args)
    assert wire.calls == [("POST", "/json/state", payload, False)]
    client.resolver.assert_awaited_once()
    assert before.state.on is True


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("info", "mac"), None),
        (("info", "mac"), "xxaabbccddeeff"),
        (("state", "on"), None),
        (("state", "on"), 1),
        (("state", "seg"), None),
        (("state", "seg", 0, "id"), None),
        (("state", "seg", 0, "id"), False),
        (("state", "seg", 0, "id"), -1),
        (("state", "seg", 0, "id"), 1),
        (("state", "seg", 0, "on"), None),
        (("state", "seg", 0, "on"), "false"),
    ],
)
async def test_incomplete_get_revokes_write_even_after_valid_read_and_echo(wire, path, value):
    client = wire.client
    await client.update()
    await client.master(on=False)
    target = wire.raw
    for key in path[:-1]:
        target = target[key]
    if value is None:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    with pytest.raises(ValueError):
        await client.update()
    assert client.last_observation is None
    with pytest.raises(ValueError, match="identity"):
        await client.master(on=True)


async def test_get_redirect_clears_evidence_and_does_not_follow(wire):
    await wire.client.update()
    wire.calls.clear()
    wire.status = 302
    with pytest.raises(WLEDError):
        await wire.client.update()
    assert wire.client.last_observation is None
    assert wire.calls == [("GET", "/json/si", None, False)]


async def test_mutating_vendor_target_cannot_retarget_a_write(wire):
    await wire.client.update()
    wire.calls.clear()
    wire.client.client.host = "192.168.1.21"
    with pytest.raises(ValueError, match="identity"):
        await wire.client.master(on=False)
    assert not wire.calls


async def test_listener_does_not_resolve_again_after_connect(wire, monkeypatch):
    ws = SimpleNamespace(closed=False, close=AsyncMock(), receive=AsyncMock(side_effect=StopAsyncIteration))
    monkeypatch.setattr(aiohttp.ClientSession, "ws_connect", AsyncMock(return_value=ws))
    await wire.client.update()
    await wire.client.connect()
    wire.client.resolver.reset_mock()
    wire.client.resolver.return_value = {"192.168.1.21"}
    with pytest.raises(StopAsyncIteration):
        await wire.client.listen(lambda device: None)
    wire.client.resolver.assert_not_awaited()
    assert wire.client.resolved_address == "192.168.1.20"


async def test_retired_listener_cannot_publish_or_disconnect_replacement(wire, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    published = []

    async def delayed_message():
        entered.set()
        await release.wait()
        old.closed = True
        return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, json=lambda: {"state": wire.echo})

    old = SimpleNamespace(closed=False, close=AsyncMock(), receive=delayed_message)
    new = SimpleNamespace(closed=False, close=AsyncMock())
    monkeypatch.setattr(aiohttp.ClientSession, "ws_connect", AsyncMock(side_effect=[old, new]))
    client = wire.client
    await client.update()

    async def listen():
        await client.connect()
        try:
            await client.listen(published.append)
        finally:
            await client.disconnect()

    task = asyncio.create_task(listen())
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        client.resolver.return_value = {"192.168.1.21"}
        await client.update()
        await client.connect()
    finally:
        release.set()
        await task
    old.close.assert_awaited_once()
    new.close.assert_not_awaited()
    assert not published
    await client.disconnect()
    new.close.assert_awaited_once()


async def test_fresh_sparse_get_is_independent_of_websocket_and_echo(wire, monkeypatch):
    client = wire.client
    ws = SimpleNamespace(closed=False, close=AsyncMock())
    monkeypatch.setattr(aiohttp.ClientSession, "ws_connect", AsyncMock(return_value=ws))
    first = await client.update()
    await client.connect()
    await client.master(on=False)
    wire.raw["info"]["mac"] = "AA:BB:CC:DD:EE:FF"
    wire.raw["state"]["seg"] = [wire.raw["state"]["seg"][0] | {"id": 7}]
    wire.raw["state"]["mainseg"] = 7
    del wire.raw["state"]["bri"]
    expected = deepcopy(wire.raw)
    second = await client.update()
    assert second is not first
    assert second.state.on and list(second.state.segments) == [7]
    assert client.last_observation == expected
    message = SimpleNamespace(type=aiohttp.WSMsgType.TEXT, json=lambda: {"state": wire.echo})
    ws.receive = AsyncMock(side_effect=[message, StopAsyncIteration])
    with pytest.raises(StopAsyncIteration):
        await client.listen(lambda device: None)
    assert second.state.on and client.last_observation == expected
    assert all(not redirect for _, _, _, redirect in wire.calls)
    await client.close()
    ws.close.assert_awaited_once()
    assert client.last_observation is None
