from __future__ import annotations

import asyncio
import ipaddress
import json
import ssl
from pathlib import Path
from typing import ClassVar

import pytest
from conftest import FIXTURE_DIR, load_ha_fixture
from hypothesis import given
from hypothesis import strategies as st

from piphi_network_shelly import shelly_client
from piphi_network_shelly.schemas import DeviceConfig
from piphi_network_shelly.shelly_client import (
    AioShellyClient,
    ShellyAuthError,
    ShellyClientError,
    build_ssl_context,
    component_type,
    merge_status,
    resolve_local_host,
)
from piphi_network_shelly.state import normalize_snapshot


def test_ha_fixture_matrix_gates_supported_static_components() -> None:
    expected = {
        "2pm_gen3": {"switch", "input"},
        "pro_3em": {"em"},
        "power_strip_gen4": {"switch"},
        "pro1cb_gen2": set(),
    }
    for fixture, kinds in expected.items():
        components, _, _ = normalize_snapshot(load_ha_fixture(fixture))
        assert {component["type"] for component in components} == kinds
        assert all(component["channel"] < 200 for component in components)


def test_fixture_provenance_is_immutable() -> None:
    assert {path.name for path in FIXTURE_DIR.glob("*.json")} == {
        "2pm_gen3.json", "pro_3em.json", "power_strip_gen4.json", "pro1cb_gen2.json"
    }
    matrix = json.loads((FIXTURE_DIR.parents[2] / "capability-matrix.json").read_text())
    assert "caed1d35" in matrix["sources"]["home_assistant_tests"]


@given(st.integers(min_value=0, max_value=199))
def test_static_component_ids_are_stable(channel: int) -> None:
    assert component_type(f"switch:{channel}") == "switch"


@given(st.integers(min_value=200, max_value=9999))
def test_dynamic_component_ids_never_leak(channel: int) -> None:
    assert component_type(f"switch:{channel}") is None


def test_partial_status_merge_ignores_unsupported_components() -> None:
    base = {"switch:0": {"output": False, "apower": 2.0}, "sys": {"uptime": 1}}
    merged = merge_status(
        base,
        {"switch:0": {"output": True}, "light:0": {"output": True}, "switch:200": {"output": True}},
    )
    assert merged["switch:0"] == {"output": True, "apower": 2.0}
    assert "light:0" not in merged
    assert "switch:200" not in merged


def test_non_finite_device_metrics_are_not_published() -> None:
    snapshot = load_ha_fixture()
    snapshot.status["switch:0"]["apower"] = float("nan")
    snapshot.status["switch:0"]["voltage"] = float("inf")

    components, metrics, units = normalize_snapshot(snapshot)

    switch = next(item for item in components if item["key"] == "switch:0")
    assert "power_w" not in switch
    assert "voltage_v" not in switch
    assert "switch_0_power_w" not in metrics
    assert "switch_0_voltage_v" not in units


@pytest.mark.anyio
async def test_dns_rebinding_public_or_mixed_answers_fail_before_connect(monkeypatch) -> None:
    loop = asyncio.get_running_loop()

    async def mixed(*_args, **_kwargs):
        return [
            (2, 1, 6, "", ("192.168.1.2", 80)),
            (2, 1, 6, "", ("8.8.8.8", 80)),
        ]

    monkeypatch.setattr(loop, "getaddrinfo", mixed)
    with pytest.raises(ShellyClientError, match="outside"):
        await resolve_local_host("shelly.local", 80)


@given(st.ip_addresses(v=4).filter(lambda value: not (value.is_private or value.is_link_local)))
def test_config_rejects_nonlocal_ipv4(address: ipaddress.IPv4Address) -> None:
    with pytest.raises(ValueError):
        DeviceConfig(id="bad", host=str(address))


def test_https_uses_required_trust_and_custom_ca(monkeypatch, tmp_path: Path) -> None:
    observed: list[str | None] = []

    class Context:
        check_hostname = True
        verify_mode = ssl.CERT_NONE

    monkeypatch.setattr(ssl, "create_default_context", lambda cafile=None: observed.append(cafile) or Context())
    config = DeviceConfig(id="tls", host="192.168.1.4", scheme="https", custom_ca_path="/app/certs/ca.pem")
    context = build_ssl_context(config)
    assert observed == ["/app/certs/ca.pem"]
    assert context.verify_mode == ssl.CERT_REQUIRED


def test_secrets_are_not_rendered_by_config() -> None:
    config = DeviceConfig(id="auth", host="192.168.1.4", password="super-secret")
    assert "super-secret" not in repr(config)
    assert config.password_value == "super-secret"


class FakeRPC:
    instances: ClassVar[list[FakeRPC]] = []

    def __init__(self, _address, callback, *, port, verify_ssl) -> None:
        self.callback = callback
        self.port = port
        self.verify_ssl = verify_ssl
        self.connected = False
        self.auth: tuple[str, str, str] | None = None
        self.calls: list[tuple[str, dict | None]] = []
        self.instances.append(self)

    async def connect(self, _session) -> None:
        self.connected = True

    def set_auth_data(self, realm, username, password) -> None:
        self.auth = (realm, username, password)

    async def call(self, method, params=None, timeout=0):
        self.calls.append((method, params))
        return {}

    async def disconnect(self) -> None:
        self.connected = False


class FakeSession:
    closed = False

    async def close(self) -> None:
        self.closed = True


@pytest.mark.anyio
@pytest.mark.parametrize("auth_enabled", [False, True])
async def test_websocket_auth_and_no_auth_paths(monkeypatch, auth_enabled: bool) -> None:
    FakeRPC.instances.clear()
    monkeypatch.setattr(shelly_client, "WsRPC", FakeRPC)
    monkeypatch.setattr(shelly_client, "resolve_local_host", lambda *_args: _async_value("192.168.1.8"))
    config = DeviceConfig(
        id="auth-path",
        host="192.168.1.8",
        password="secret" if auth_enabled else None,
    )
    client = AioShellyClient(config)
    monkeypatch.setattr(client, "_ensure_session", lambda: _async_value(FakeSession()))
    info = {
        "gen": 3,
        "id": "shelly-test-aabbccddeeff",
        "mac": "AABBCCDDEEFF",
        "auth_en": auth_enabled,
        "auth_domain": "shelly-test-aabbccddeeff",
    }
    monkeypatch.setattr(client, "_http_rpc", lambda _method: _async_value(info))
    await client.connect(lambda *_args: None)
    rpc = FakeRPC.instances[-1]
    assert rpc.calls == [("Shelly.GetStatus", None)]
    assert (rpc.auth is not None) is auth_enabled
    await client.close()


@pytest.mark.anyio
async def test_auth_required_without_password_and_gen1_are_rejected(monkeypatch) -> None:
    FakeRPC.instances.clear()
    monkeypatch.setattr(shelly_client, "WsRPC", FakeRPC)
    monkeypatch.setattr(shelly_client, "resolve_local_host", lambda *_args: _async_value("192.168.1.8"))
    for info, error in (
        ({"gen": 3, "id": "shelly-test", "mac": "AABBCCDDEEFF", "auth_en": True}, ShellyAuthError),
        ({"gen": 1, "id": "shelly-test", "mac": "AABBCCDDEEFF", "auth_en": False}, ShellyClientError),
    ):
        client = AioShellyClient(DeviceConfig(id="reject", host="192.168.1.8"))
        monkeypatch.setattr(client, "_ensure_session", lambda: _async_value(FakeSession()))
        monkeypatch.setattr(client, "_http_rpc", lambda _method, value=info: _async_value(value))
        with pytest.raises(error):
            await client.connect(lambda *_args: None)
        await client.close()


@pytest.mark.anyio
async def test_http_snapshot_and_switch_rpc_are_bounded(monkeypatch) -> None:
    client = AioShellyClient(DeviceConfig(id="snapshot", host="192.168.1.8"))
    client._device_info = {"gen": 3, "mac": "AABBCCDDEEFF"}
    results = {
        "Shelly.GetStatus": {"switch:0": {"output": True}},
        "Shelly.GetConfig": {"switch:0": {"id": 0}},
        "Shelly.ListMethods": {"methods": ["Switch.Set"]},
    }
    monkeypatch.setattr(client, "_http_rpc", lambda method: _async_value(results[method]))
    snapshot = await client.snapshot()
    assert snapshot.methods == {"Switch.Set"}
    client._rpc = FakeRPC("192.168.1.8", lambda *_args: None, port=80, verify_ssl=False)
    client._rpc.connected = True
    await client.set_switch(0, True)
    assert client._rpc.calls == [("Switch.Set", {"id": 0, "on": True})]
    await client.close()


@pytest.mark.anyio
async def test_battery_sleeper_is_rejected_from_http_snapshot(monkeypatch) -> None:
    client = AioShellyClient(DeviceConfig(id="sleeper", host="192.168.1.8"))
    client._device_info = {"gen": 3, "mac": "AABBCCDDEEFF"}
    results = {
        "Shelly.GetStatus": {"sys": {"wakeup_period": 3600}},
        "Shelly.GetConfig": {},
        "Shelly.ListMethods": {"methods": []},
    }
    monkeypatch.setattr(client, "_http_rpc", lambda method: _async_value(results[method]))

    with pytest.raises(ShellyClientError, match="battery-powered and sleeping"):
        await client.snapshot()


async def _async_value(value):
    return value
