from __future__ import annotations

import asyncio
import json
import ssl
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from piphi_network_bambu_lab import state
from piphi_network_bambu_lab.contract import CONFIG_SCHEMA
from piphi_network_bambu_lab.main import app
from piphi_network_bambu_lab.mqtt_client import MAX_REPORT_BYTES, PrinterMqttSession
from piphi_network_bambu_lab.schemas import DeviceConfig

ROOT = Path(__file__).parents[1]
PRINTER = json.loads((ROOT / "examples/config.json").read_text())


def test_config_requires_private_lan_and_explicit_developer_mode() -> None:
    base = {"id": "printer-test", "host": "192.168.1.50", "serial": "abc123456", "model": "P1S", "access_code": "secretcode", "developer_mode_acknowledged": True}
    config = DeviceConfig.model_validate(base)
    assert config.serial == "ABC123456"
    assert "secretcode" not in repr(config)
    for bad in ({**base, "host": "8.8.8.8"}, {**base, "host": "127.0.0.1"}, {**base, "developer_mode_acknowledged": False}):
        with pytest.raises(ValueError):
            DeviceConfig.model_validate(bad)


def test_certificate_requires_exact_configured_serial() -> None:
    session = PrinterMqttSession(host="192.168.1.50", serial="ABC123456", access_code="secretcode", on_report=lambda _: None, on_offline=lambda: None)
    good = SimpleNamespace(getpeercert=lambda: {"subject": ((('commonName', 'ABC123456'),),)})
    bad = SimpleNamespace(getpeercert=lambda: {"subject": ((('commonName', 'OTHER'),),)})
    session.verify_socket(good)
    with pytest.raises(ssl.CertificateError):
        session.verify_socket(bad)


def test_mqtt_filters_topics_payloads_and_rate_limits_refresh(monkeypatch) -> None:
    reports = []
    session = PrinterMqttSession(host="192.168.1.50", serial="ABC123456", access_code="secretcode", on_report=reports.append, on_offline=lambda: None)
    session._handle_message(None, None, SimpleNamespace(topic="other", payload=b'{}'))
    session._handle_message(None, None, SimpleNamespace(topic=session.report_topic, payload=b"not json"))
    session._handle_message(None, None, SimpleNamespace(topic=session.report_topic, payload=b"x" * (MAX_REPORT_BYTES + 1)))
    assert reports == []
    payload = {"print": {"command": "push_status", "gcode_state": "RUNNING"}}
    session._handle_message(None, None, SimpleNamespace(topic=session.report_topic, payload=json.dumps(payload).encode()))
    assert reports == [payload]
    published = []
    session._client = SimpleNamespace(publish=lambda *args, **kwargs: published.append((args, kwargs)) or SimpleNamespace(rc=0))
    session.connected = True
    monkeypatch.setattr("piphi_network_bambu_lab.mqtt_client.monotonic", lambda: 10)
    assert session.request_full_status() is True
    assert session.request_full_status() is False
    assert len(published) == 1
    assert published[0][0][0] == session.request_topic
    assert json.loads(published[0][0][1])["pushing"]["command"] == "pushall"


def test_paho_session_sets_tls_and_serial_check_before_connect(monkeypatch) -> None:
    mqtt = pytest.importorskip("paho.mqtt.client")
    calls = []
    monkeypatch.setattr(mqtt.Client, "connect_async", lambda self, *args, **kwargs: calls.append(("connect", args)))
    monkeypatch.setattr(mqtt.Client, "loop_start", lambda self: calls.append(("loop",)))
    session = PrinterMqttSession(host="192.168.1.50", serial="ABC123456", access_code="secretcode", on_report=lambda _: None, on_offline=lambda: None)
    session.start()
    assert session._client._ssl_context.verify_mode == ssl.CERT_REQUIRED
    assert session._client._ssl_context.check_hostname is False
    assert session._client.suppress_exceptions is False
    assert session._client._reconnect_min_delay == 5
    assert session._client._reconnect_max_delay == 60
    assert callable(session._client.on_socket_open)
    bad_peer = SimpleNamespace(getpeercert=lambda: {"subject": ((('commonName', 'OTHER'),),)})
    with pytest.raises(ssl.CertificateError):
        session._client.on_socket_open(session._client, None, bad_peer)
    assert calls == [("connect", ("192.168.1.50", 8883)), ("loop",)]


async def test_refresh_window_spans_rotation_reconnect_and_uncertain_publish(monkeypatch):
    from unittest.mock import Mock

    now = 10
    monkeypatch.setattr("piphi_network_bambu_lab.mqtt_client.monotonic", lambda: now)
    peer = Mock()
    peer.publish.return_value.rc = 4

    def start(session):
        session._client = peer
        session._handle_connect(peer, None, None, 0, None)

    monkeypatch.setattr(PrinterMqttSession, "start", start)
    config = DeviceConfig.model_validate(PRINTER | {"serial": "ROTATE001"})
    await state.apply_config(config)
    now += 299
    await state.apply_config(DeviceConfig.model_validate(
        PRINTER | {"serial": config.serial, "host": "192.168.1.51", "access_code": "new-code"}
    ))
    state._sessions[config.id]._handle_connect(peer, None, None, 0, None)
    assert state.request_refresh(config.id) is False
    assert peer.publish.call_count == 1
    peer.publish.return_value.rc = 0
    now += 1
    assert state.request_refresh(config.id) is True
    assert peer.publish.call_count == 2


def test_simultaneous_refreshes_share_one_attempt():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from unittest.mock import Mock

    peer = Mock()
    peer.publish.return_value.rc = 0
    barrier = Barrier(4)

    def attempt(_):
        session = PrinterMqttSession(host="192.168.1.50", serial="RACING001",
            access_code="test-code", on_report=lambda _: None, on_offline=lambda: None)
        session._client = peer
        session.connected = True
        barrier.wait(timeout=3)
        return session.request_full_status()

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(attempt, range(4))).count(True) == 1
    assert peer.publish.call_count == 1


async def test_example_targets_match_runtime_entities(mock_mqtt, runtime_headers):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        client.headers.update(runtime_headers)
        assert (await client.post("/config", json=PRINTER)).status_code == 200
        entity = (await client.get("/entities")).json()["entities"][0]
        assert json.loads((ROOT / "examples/entity-response.json").read_text())["entities"] == [entity]
        command = json.loads((ROOT / "examples/command.json").read_text())
        for key in ("config_id", "device_id"):
            assert command["target"][key] == entity[key]
        receipt = (await client.post("/command", json=command)).json()
        assert receipt["ok"] and receipt["requested"] and receipt["reason"] is None


def test_setup_only_offers_real_printers() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    assert "simulation_mode" not in manifest["config"]["editable_fields"]
    assert "simulation_mode" not in CONFIG_SCHEMA["schema"]["properties"]
    assert "simulation_mode" not in DeviceConfig.model_json_schema()["properties"]
    with pytest.raises(ValueError):
        DeviceConfig.model_validate({"id": "legacy", "simulation_mode": True})


@pytest.mark.anyio
async def test_real_report_and_disconnect_update_state_without_secrets(mock_mqtt, monkeypatch) -> None:
    sent = []
    delivered = asyncio.Event()

    def capture(**kwargs):
        sent.append(kwargs)
        delivered.set()

    monkeypatch.setattr(state, "schedule_telemetry_delivery", capture)
    config = DeviceConfig.model_validate({"id": "report-test", "host": "192.168.1.50", "serial": "ABC123456", "model": "P1S", "access_code": "secretcode", "developer_mode_acknowledged": True})
    try:
        await state.apply_config(config)
        assert state.current_state(config.id)["connected"] is False
        assert "secretcode" not in str(state.registry.entries)
        assert "ABC123456" not in str(state.registry.entries)
        mock_mqtt.instances[0].kwargs["on_report"]({
            "print": {"command": "push_status", "gcode_state": "RUNNING",
                      "mc_percent": 62, "gcode_file": "private-file.3mf"}
        })
        await asyncio.wait_for(delivered.wait(), timeout=1)
        assert state.current_state(config.id)["print_progress_percent"] == 62
        assert state.current_state(config.id)["connected"] is True
        assert "private-file.3mf" not in str(state.registry.state_snapshots)
        assert sent[-1]["metrics"]["print_progress_percent"] == 62
        assert sent[-1]["metrics"]["simulation_mode"] is False
        await state.mark_offline(config.id)
        assert state.current_state(config.id)["connected"] is False
        assert state.current_state(config.id)["stale"] is True
        assert state._reports[config.id]["print_progress_percent"] == 62
    finally:
        await state.remove_config(config.id)


@pytest.mark.anyio
@pytest.mark.parametrize("value", [True, 0, 1, "false", "true", None, [], {}])
@pytest.mark.parametrize("route", ["/config", "/config/sync"])
async def test_legacy_selection_fails_before_effects(mock_mqtt, route, value, runtime_headers):
    bad = dict(PRINTER, simulation_mode=value)
    body = bad if route == "/config" else {
        "container_id": "bambu",
        "configs": [dict(PRINTER, id="first", serial="OTHER12345"), bad],
    }
    auth = state.runtime.auth.resolve()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(route, json=body, headers=runtime_headers)
    assert response.status_code == 422
    assert PRINTER["access_code"] not in response.text
    assert state.runtime.auth.resolve() == auth
    assert not mock_mqtt.instances
    assert not state.registry.entries
    assert not state.registry.recent_events


async def test_invalid_sync_envelope_cannot_remove_active_printer(mock_mqtt, runtime_headers):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        client.headers.update(runtime_headers)
        response = await client.post("/config", json=dict(PRINTER, simulation_mode=False))
        assert response.status_code == 200
        response = await client.post("/config/sync", json={
            "container_id": "bambu", "simulation_mode": True,
            "configs": [], "deleted_config_ids": [PRINTER["id"]],
        })
    assert response.status_code == 422
    assert state.registry.ids() == [PRINTER["id"]]
    assert mock_mqtt.instances[0].connected


async def test_explicit_false_still_requires_real_printer_and_uses_mqtt(mock_mqtt):
    with pytest.raises(ValueError):
        DeviceConfig.model_validate({"id": "legacy", "simulation_mode": False})
    config = DeviceConfig.model_validate(dict(PRINTER, simulation_mode=False))
    await state.apply_config(config)
    assert mock_mqtt.instances[0].kwargs["serial"] == PRINTER["serial"]
    assert state.current_state(config.id)["simulation_mode"] is False
    with pytest.raises(ValueError):
        await state.apply_config(config.model_copy(update={"simulation_mode": True}))
    assert len(mock_mqtt.instances) == 1
