from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from piphi_network_modbus import state
from piphi_network_modbus.app import create_app

pytestmark = pytest.mark.anyio
KEYS = ("id", "config_id", "configId")
PATHS = ("/deconfigure", "/deconfigure/first")
INSTALL = "00000000-0000-4000-8000-000000000001"


@pytest.fixture
async def targets(monkeypatch, core_headers):
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALL)
    for attr, value in (("entries", {}), ("state_snapshots", {}), ("recent_events", [])):
        monkeypatch.setattr(state.registry, attr, value)
    for cache in ("tcp_clients", "point_models", "composite_models", "sidecar_clients", "sidecar_replay"):
        monkeypatch.setattr(state, cache, {})
    monkeypatch.setattr(state, "sidecar_client_factory", lambda: pytest.fail("unexpected sidecar access"))
    monkeypatch.setattr(state, "tcp_client_factory", lambda *_a, **_kw: pytest.fail("unexpected TCP access"))
    for key in ("first", "second"):
        state.registry.set(key, {
            "config_id": key, "device_id": key, "container_id": "secured-container",
            "integration_id": INSTALL, "config": {"transport": "tcp"},
        })
        state.registry.update_state(key, {"connected": True}, device_id=key)
        state.tcp_clients[key] = SimpleNamespace(close=AsyncMock())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://parent", headers=core_headers,
    ) as client:
        yield client


def assert_untouched():
    assert set(state.registry.ids()) == {"first", "second"}
    assert set(state.registry.state_snapshots) == {"first", "second"}
    assert not state.registry.recent_events
    for key in ("first", "second"):
        state.tcp_clients[key].close.assert_not_awaited()


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("level", ["outer", "config"])
@pytest.mark.parametrize("alias", KEYS)
async def test_conflict_cannot_remove_either_target(targets, path, level, alias):
    payload = {**dict.fromkeys(KEYS, "first"), "config": dict.fromkeys(KEYS, "first")}
    (payload if level == "outer" else payload["config"])[alias] = "second"
    result = await targets.post(path, json=payload)
    assert_untouched()
    assert result.status_code == 422 and "removed" not in result.json()


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("bad", [None, False, 1, [], {}, "", " ", " first", "first ", "FIRST"])
async def test_invalid_alias_is_never_coerced_or_ignored(targets, path, bad):
    for payload in (
        {"config_id": bad, "configId": "first"},
        {"config_id": "first", "config": {"id": bad}},
        {"config_id": "first", "config": {"configId": bad}},
    ):
        result = await targets.post(path, json=payload)
        assert result.status_code == 422
        assert_untouched()


@pytest.mark.parametrize("path", PATHS)
async def test_bad_envelope_and_duplicate_keys_do_not_dispatch(targets, path):
    for raw in (
        '{"config_id":"first","config":null}',
        '{"config_id":"first","config":["private-canary"]}',
        '{"config_id":"first","config":{"id":"second","id":"first"}}',
        '{"config_id":"second","config_id":"first"}',
    ):
        result = await targets.post(path, content=raw, headers={"content-type": "application/json"})
        assert result.status_code == 422 and "private-canary" not in result.text
        assert_untouched()


async def test_path_is_authoritative_even_without_outer_id(targets):
    for raw in ('{"configId":"second"}', '{"config":{"id":"second"}}', 'null', '[]'):
        result = await targets.post("/deconfigure/first", content=raw)
        assert result.status_code == 422
        assert_untouched()
    for path in ("/deconfigure/%20", "/deconfigure/first%20"):
        assert (await targets.post(path)).status_code == 422
        assert_untouched()


async def test_missing_outer_selector_is_not_inferred_from_provider_data(targets):
    for payload in ({}, {"config": {"id": "first"}}, {"id": "first"}):
        result = await targets.post("/deconfigure", json=payload)
        assert result.json() == {"ok": False, "reason": "missing config_id"}
        assert_untouched()


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("alias", ["config_id", "configId", "both"])
async def test_matching_core_envelope_removes_only_requested_target(targets, path, alias):
    ids = dict.fromkeys(KEYS, "first")
    payload = {
        **(ids if alias == "both" else {alias: "first"}),
        "config": {
            **ids, "integration_id": INSTALL, "container_id": "secured-container",
            "device_id": "other-device", "points": [{"id": "second"}],
            "provider": {"id": "second", "configId": "provider-private-canary"},
        },
    }
    first = state.tcp_clients["first"]
    result = await targets.post(path, json=payload)
    assert result.status_code == 200
    assert result.json() == {
        "status": "deconfigured", "config_id": "first", "removed": True,
        "metadata": {"remaining_configs": ["second"]},
    }
    first.close.assert_awaited_once_with()
    assert state.registry.ids() == ["second"] and len(state.registry.recent_events) == 1
    assert (await targets.post("/deconfigure/first")).json()["removed"] is False
    state.tcp_clients["second"].close.assert_not_awaited()


async def test_bodyless_path_and_auth_precedence(targets):
    invalid = {"config_id": "second", "config": {"id": "first"}}
    result = await targets.post("/deconfigure/first", json=invalid, headers={"X-Container-Id": "other"})
    assert result.status_code == 401
    assert_untouched()
    receipt = await targets.post("/deconfigure/first")
    assert receipt.json()["removed"] is True and state.registry.ids() == ["second"]
