from __future__ import annotations

import importlib
import json
import math
import time
from copy import deepcopy
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from piphi_runtime_testkit_python import build_runtime_headers

from piphi_network_thinqconnect.app import app
from piphi_network_thinqconnect.lib.client import ThinQClientError, classify_thinq_error
from piphi_network_thinqconnect.lib.normalization import build_command_catalog
from piphi_network_thinqconnect.lib.privacy import REDACTED, redact_sensitive
from piphi_network_thinqconnect.lib.store import credential_store, registry, runtime_context

config_module = importlib.import_module("piphi_network_thinqconnect.contract.config.routes")
command_module = importlib.import_module("piphi_network_thinqconnect.contract.command.router")
discovery_module = importlib.import_module("piphi_network_thinqconnect.contract.discovery.discovery")
state_module = importlib.import_module("piphi_network_thinqconnect.contract.state.router")


class _DummyTask:
    def done(self) -> bool:
        return True

    def cancel(self) -> None:
        return None


def managed_headers():
    return build_runtime_headers(container_id="runtime-456", internal_token="secret-token")


def reset_runtime_state() -> None:
    registry.entries.clear()
    registry.state_snapshots.clear()
    registry.recent_events.clear()
    credential_store.clear()
    runtime_context.auth.container_id = ""
    runtime_context.auth.internal_token = ""
    runtime_context.process_state.background_tasks.clear()


def wait_for(condition, *, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError("Timed out waiting for background delivery to complete.")


def _ac_snapshot() -> dict:
    return {
        "device": {
            "deviceId": "device-ac-1",
            "deviceType": "DEVICE_AIR_CONDITIONER",
            "deviceName": "Living Room AC",
            "modelName": "DualCool",
        },
        "status": {
            "current_temperature_c": 23.5,
            "target_temperature_c": 24.0,
            "humidity": 45,
            "filter_remain_percent": 74,
            "operation": "OFF",
            "mode": "COOL",
            "online": True,
        },
        "profile": {
            "main": {
                "resources": ["temperature", "humidity", "operation"],
            }
        },
        "available_controls": [
            {
                "method": "set_operation",
                "parameters": [
                    {"name": "operation", "options": ["ON", "OFF"]},
                ],
            },
            {
                "method": "set_mode",
                "parameters": [
                    {"name": "mode", "options": ["COOL", "HEAT", "DRY"]},
                ],
            },
            {
                "method": "set_target_temperature",
                "parameters": [
                    {
                        "name": "temperature",
                        "type": "number",
                        "min": 16,
                        "max": 30,
                        "unit": "°C",
                    }
                ],
            },
        ],
        "client_id": "generated-client-id",
    }


def _fridge_snapshot() -> dict:
    return {
        "device": {
            "deviceId": "fridge-1",
            "deviceType": "DEVICE_REFRIGERATOR",
            "deviceName": "Kitchen Fridge",
            "modelName": "LFXS26973S",
        },
        "status": {
            "door_state": "CLOSED",
            "current_state": "IDLE",
            "fresh_air_filter_remain_percent": 81,
            "target_temperature_c": 3,
            "online": True,
        },
        "profile": {},
        "available_controls": [
            {
                "method": "set_target_temperature",
                "parameters": [
                    {
                        "name": "temperature",
                        "type": "number",
                        "min": 1,
                        "max": 7,
                        "unit": "°C",
                    }
                ],
            },
            {
                "method": "set_express_mode",
                "parameters": [
                    {"name": "express_mode", "options": ["ON", "OFF"]},
                ],
            },
            {
                "method": "set_power_save",
                "parameters": [
                    {"name": "power_save", "options": ["ON", "OFF"]},
                ],
            },
        ],
        "client_id": "generated-client-id-fridge",
    }


def test_discovery_returns_mixed_thinq_devices(monkeypatch) -> None:
    reset_runtime_state()

    async def fake_discover_devices(**_kwargs):
        return [
            {
                "id": "device-ac-1",
                "device_id": "device-ac-1",
                "device_name": "Living Room AC",
                "device_type": "DEVICE_AIR_CONDITIONER",
            },
            {
                "id": "fridge-1",
                "device_id": "fridge-1",
                "device_name": "Kitchen Fridge",
                "device_type": "DEVICE_REFRIGERATOR",
            },
        ]

    monkeypatch.setattr(discovery_module.thinq_client, "discover_devices", fake_discover_devices)

    with TestClient(app) as client:
        response = client.post(
            "/discover",
            json={
                "access_token": "token-1",
                "country_code": "US",
                "client_id": "client-1",
            },
            headers=managed_headers(),
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["devices"]) == 2
    assert payload["devices"][0]["device_type"] == "DEVICE_AIR_CONDITIONER"
    assert payload["devices"][1]["device_type"] == "DEVICE_REFRIGERATOR"


def test_runtime_contract_declares_automation_endpoints() -> None:
    reset_runtime_state()
    with TestClient(app) as client:
        response = client.get(
            "/contract",
            headers=managed_headers(),
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["integration_id"] == "lg-thinq-connect-api"
    assert payload["endpoints"] == {
        "health": "/health",
        "accounts": "/accounts",
        "entities": "/entities",
        "events": "/events",
        "command": "/command",
        "state": "/state",
        "config": "/config",
        "config_sync": "/configs/sync",
    }
    assert set(payload["required"]) == {
        "health",
        "accounts",
        "entities",
        "events",
        "command",
        "state",
        "config",
        "config_sync",
    }


@pytest.mark.parametrize("path", ["/discover", "/discovery", "/config", "/config/sync", "/configs/sync"])
@pytest.mark.parametrize("value", [True, False, None])
def test_legacy_setting_rejected_before_io(monkeypatch, path, value) -> None:
    reset_runtime_state()
    calls = []

    async def unexpected(**kwargs):
        calls.append(True)
        raise ThinQClientError("unexpected provider call")

    monkeypatch.setattr(discovery_module.thinq_client, "discover_devices", unexpected)
    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", unexpected)
    headers = managed_headers()
    valid = {
        "id": "first",
        "device_id": "one",
        "device_type": "DEVICE_WASHER",
        "country_code": "US",
        "access_token": "private-pat",
    }
    payload = dict(valid, id="second", device_id="sim-thinq-ac", simulation_mode=value)
    if path.endswith("/sync"):
        payload = {"container_id": "runtime-456", "configs": [valid, payload]}
    with TestClient(app) as client:
        response = client.post(path, json=payload, headers=headers)
    assert not calls
    assert response.status_code == 422
    assert "private-pat" not in response.text
    assert "simulation_mode" in response.text
    assert not registry.ids() and not credential_store


@pytest.mark.parametrize("path", ["/config", "/config/sync", "/configs/sync", "/discover"])
def test_validation_errors_hide_submitted_values(path) -> None:
    reset_runtime_state()
    headers = managed_headers()
    payload = {
        "id": "incomplete",
        "country_code": "US",
        "access_token": "PAT-CANARY",
        "metadata": {"nested": "PRIVATE-CANARY"},
    }
    prefix = ["body"]
    missing = "device_id"
    if path.endswith("/sync"):
        payload = {"container_id": "runtime-456", "configs": [payload]}
        prefix.extend(["configs", 0])
    elif path == "/discover":
        payload = {"access_token": payload}
        missing = "access_token"

    response = TestClient(app).post(path, json=payload, headers=headers)
    assert response.status_code == 422
    assert "CANARY" not in response.text
    errors = response.json()["detail"]
    assert any(error["loc"] == [*prefix, missing] for error in errors)
    assert all(set(error) == {"loc", "type", "msg"} for error in errors)


def test_validation_handler_hides_unknown_location_keys() -> None:
    import asyncio
    import json

    from fastapi import Request
    from fastapi.exceptions import RequestValidationError
    from piphi_network_thinqconnect.app import validation_error

    error = RequestValidationError([{
        "loc": ("body", "configs", 2, "PAT-CANARY", "access_token"),
        "type": "string_type",
        "msg": "Invalid value",
    }])
    response = asyncio.run(validation_error(Request({"type": "http"}), error))
    assert response.status_code == 422
    assert b"PAT-CANARY" not in response.body
    assert json.loads(response.body)["detail"][0]["loc"] == [
        "body", "configs", 2, REDACTED, "access_token",
    ]


def test_legacy_snapshot_restore_rejected_before_apply(tmp_path) -> None:
    import asyncio
    import json
    from unittest.mock import AsyncMock

    from piphi_runtime_kit_python import rehydrate_runtime_configs
    from pydantic import ValidationError
    from piphi_network_thinqconnect.lib.schemas import RuntimeConfigSnapshot, ThinQDeviceConfig

    reset_runtime_state()
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps({"container_id": "legacy", "configs": [{
        "id": "old", "device_id": "one", "device_type": "DEVICE_WASHER",
        "country_code": "US", "access_token": "private-pat", "simulation_mode": False,
    }]}))
    apply = AsyncMock()
    with pytest.raises(ValidationError, match="simulation_mode"):
        asyncio.run(rehydrate_runtime_configs(
            runtime_context=runtime_context, client=AsyncMock(), apply_snapshot=apply,
            config_model=ThinQDeviceConfig, snapshot_model=RuntimeConfigSnapshot,
            snapshot_path=path,
        ))
    apply.assert_not_awaited()


def test_discovery_with_provider_peer(provider_peer) -> None:
    reset_runtime_state()

    with TestClient(app) as client:
        response = client.post(
            "/discover",
            json={"access_token": "peer-token"},
            headers=managed_headers(),
        )

    assert response.status_code == 200
    devices = response.json()["devices"]
    assert [device["device_id"] for device in devices] == [
        "sim-thinq-washer",
        "sim-thinq-fridge",
        "sim-thinq-ac",
    ]


@pytest.fixture
def core_posts(monkeypatch):
    posts = {"telemetry": [], "ingest": []}

    async def capture(self, request):
        assert request.method == "POST"
        posts[request.url.path.rsplit("/", 1)[-1]].append(request)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", capture)
    return posts


def test_config_apply_sends_telemetry_and_event(core_posts, monkeypatch) -> None:
    reset_runtime_state()
    poll_task_start_entries = []

    async def fake_fetch_device_snapshot(**_kwargs):
        snapshot = _ac_snapshot()
        snapshot["status"].update({
            "timestamp": 1_700_000_000_000,
            "diagnostics": {"timestamp": 42},
            "timestamp_offset": 0,
        })
        return snapshot

    def fake_start_device_poll_task(*, device_id):
        poll_task_start_entries.append(registry.get(device_id))
        return _DummyTask()

    monkeypatch.setattr(config_module, "wall_time", lambda: datetime.fromtimestamp(1_700_000_030, UTC), raising=False)
    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    monkeypatch.setattr(config_module, "start_device_poll_task", fake_start_device_poll_task)

    headers = build_runtime_headers(container_id="runtime-456", internal_token="secret-token")

    with TestClient(app) as client:
        response = client.post(
            "/config",
            json={
                "id": "cfg-ac-1",
                "config_id": "cfg-ac-1",
                "device_id": "device-ac-1",
                "device_name": "Living Room AC",
                "device_type": "DEVICE_AIR_CONDITIONER",
                "access_token": "pat-1",
                "country_code": "US",
                "alias": "Main AC",
            },
            headers=headers,
        )
        assert response.status_code == 200
        assert response.json()["config_id"] == "cfg-ac-1"

        wait_for(lambda: core_posts["telemetry"] and core_posts["ingest"])

    telemetry_request, = core_posts["telemetry"]
    event_request, = core_posts["ingest"]
    event = json.loads(event_request.content)
    telemetry = json.loads(telemetry_request.content)
    assert telemetry["device_id"] == event["device_id"] == "device-ac-1"
    assert telemetry["config_id"] == event["config_id"] == "cfg-ac-1"
    assert event["type"] == "device.configured"
    telemetry_headers = {key.lower(): value for key, value in telemetry_request.headers.items()}
    event_headers = {key.lower(): value for key, value in event_request.headers.items()}

    assert telemetry_headers["x-container-id"] == "runtime-456"
    assert telemetry_headers["x-piphi-integration-token"] == "secret-token"
    assert event_headers["x-container-id"] == "runtime-456"
    assert event_headers["x-piphi-integration-token"] == "secret-token"
    metrics = telemetry["metrics"]
    assert datetime.fromisoformat(telemetry["timestamp"]) == datetime.fromtimestamp(1_700_000_000, UTC)
    assert "timestamp" not in metrics
    assert "diagnostics_timestamp" not in metrics
    assert metrics["timestamp_offset"] == 0
    assert metrics["current_temperature_c"] == 23.5
    assert metrics["temperature"] == 23.5
    assert metrics["target_temperature"] == 24.0
    assert metrics["filter_life"] == 74
    assert metrics["switch"] is False
    assert telemetry["units"]["temperature"] == "°C"
    assert telemetry["units"]["current_temperature_c"] == "°C"
    assert len(poll_task_start_entries) == 1
    assert poll_task_start_entries[0] is not None
    assert registry.get("cfg-ac-1")["task"].done()


def test_config_apply_registers_opt_in_push_with_runtime_identity(monkeypatch) -> None:
    reset_runtime_state()
    added_entries = []

    class FakePushSupervisor:
        async def add_device(self, entry):
            added_entries.append(entry)

    async def fake_fetch_device_snapshot(**_kwargs):
        return _fridge_snapshot()

    monkeypatch.setattr(
        config_module.thinq_client,
        "fetch_device_snapshot",
        fake_fetch_device_snapshot,
    )
    monkeypatch.setattr(
        config_module,
        "start_device_poll_task",
        lambda **_kwargs: _DummyTask(),
    )
    monkeypatch.setattr(
        config_module,
        "get_push_supervisor",
        lambda: FakePushSupervisor(),
    )
    headers = build_runtime_headers(
        container_id="runtime-456",
        internal_token="secret-token",
    )

    with TestClient(app) as client:
        response = client.post(
            "/config",
            json={
                "id": "cfg-fridge-push",
                "config_id": "cfg-fridge-push",
                "device_id": "fridge-1",
                "device_name": "Kitchen Fridge",
                "device_type": "DEVICE_REFRIGERATOR",
                "access_token": "pat-1",
                "country_code": "US",
                "client_id": "account-client-id",
                "push_events_enabled": True,
            },
            headers=headers,
        )

    assert response.status_code == 200
    assert response.json()["metadata"]["push_events_enabled"] is True
    assert len(added_entries) == 1
    assert added_entries[0]["id"] == "cfg-fridge-push"
    assert added_entries[0]["device_id"] == "fridge-1"
    assert added_entries[0]["push_events_enabled"] is True


def test_config_apply_keeps_real_polling_task_alive_and_cleans_up(
    core_posts, monkeypatch
) -> None:
    reset_runtime_state()
    samples = 0

    async def fake_fetch_device_snapshot(**_kwargs):
        nonlocal samples
        samples += 1
        snapshot = _ac_snapshot()
        snapshot["status"]["timestamp"] = 1_700_000_000_000 + samples
        return snapshot

    monkeypatch.setattr(config_module, "wall_time", lambda: datetime.fromtimestamp(1_700_000_030, UTC), raising=False)
    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    monkeypatch.setattr(config_module, "_poll_interval", lambda _entry: 0.02)
    headers = build_runtime_headers(container_id="runtime-456", internal_token="secret-token")
    payload = {
        "id": "cfg-ac-polling",
        "config_id": "cfg-ac-polling",
        "device_id": "device-ac-polling",
        "device_name": "Polling AC",
        "device_type": "DEVICE_AIR_CONDITIONER",
        "access_token": "pat-1",
        "country_code": "US",
    }

    with TestClient(app) as client:
        first = client.post("/config", json=payload, headers=headers)
        assert first.status_code == 200
        first_task = registry.get("cfg-ac-polling")["task"]
        assert not first_task.done()
        wait_for(lambda: len(core_posts["telemetry"]) >= 2)

        second = client.post("/config", json=payload, headers=headers)
        assert second.status_code == 200
        second_task = registry.get("cfg-ac-polling")["task"]
        assert second_task is not first_task
        wait_for(first_task.done)
        assert first_task.cancelled()
        assert not second_task.done()

        removed = client.post(
            "/deconfigure",
            json={"config": {"id": "cfg-ac-polling"}},
            headers=headers,
        )
        assert removed.status_code == 200
        wait_for(second_task.done)
        assert second_task.cancelled()

        shutdown_payload = {**payload, "id": "cfg-shutdown", "config_id": "cfg-shutdown"}
        assert client.post("/config", json=shutdown_payload, headers=headers).status_code == 200
        shutdown_task = registry.get("cfg-shutdown")["task"]
        assert not shutdown_task.done()

    assert shutdown_task.done()
    assert shutdown_task.cancelled()
    assert len(core_posts["telemetry"]) >= 2
    telemetry_headers = {
        key.lower(): value for key, value in core_posts["telemetry"][-1].headers.items()
    }
    assert telemetry_headers["x-container-id"] == "runtime-456"
    assert telemetry_headers["x-piphi-integration-token"] == "secret-token"


def test_config_apply_rolls_back_when_poll_task_cannot_start(monkeypatch) -> None:
    reset_runtime_state()
    async def fake_fetch_device_snapshot(**_kwargs):
        return _ac_snapshot()

    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    monkeypatch.setattr(
        config_module,
        "start_device_poll_task",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("poll task failed")),
    )
    headers = build_runtime_headers(container_id="runtime-456", internal_token="secret-token")

    with TestClient(app) as client, pytest.raises(RuntimeError, match="poll task failed"):
        client.post(
            "/config",
            json={
                "id": "cfg-ac-rollback",
                "config_id": "cfg-ac-rollback",
                "device_id": "device-ac-rollback",
                "device_name": "Rollback AC",
                "device_type": "DEVICE_AIR_CONDITIONER",
                "access_token": "pat-1",
                "country_code": "US",
            },
            headers=headers,
        )

    assert registry.get("cfg-ac-rollback") is None


def test_config_apply_awaits_poll_task_when_registry_entry_disappears(monkeypatch) -> None:
    reset_runtime_state()
    async def fake_fetch_device_snapshot(**_kwargs):
        return _ac_snapshot()

    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    original_start = config_module.start_device_poll_task
    captured_tasks = []

    def start_then_remove(*, device_id):
        task = original_start(device_id=device_id)
        captured_tasks.append(task)
        registry.remove(device_id)
        return task

    monkeypatch.setattr(config_module, "start_device_poll_task", start_then_remove)
    headers = build_runtime_headers(container_id="runtime-456", internal_token="secret-token")

    with TestClient(app) as client, pytest.raises(RuntimeError, match="disappeared"):
        client.post(
            "/config",
            json={
                "id": "cfg-ac-disappeared",
                "config_id": "cfg-ac-disappeared",
                "device_id": "device-ac-disappeared",
                "device_name": "Disappearing AC",
                "device_type": "DEVICE_AIR_CONDITIONER",
                "access_token": "pat-1",
                "country_code": "US",
            },
            headers=headers,
        )

    assert registry.get("cfg-ac-disappeared") is None
    assert len(captured_tasks) == 1
    assert captured_tasks[0].done()
    assert captured_tasks[0].cancelled()


def test_config_apply_does_not_start_polling_when_initial_validation_crashes(monkeypatch) -> None:
    reset_runtime_state()
    captured_tasks = []
    original_start = config_module.start_device_poll_task

    def capture_task(*, device_id):
        task = original_start(device_id=device_id)
        captured_tasks.append(task)
        return task

    async def crash_refresh(_device):
        raise RuntimeError("unexpected refresh failure")

    monkeypatch.setattr(config_module, "start_device_poll_task", capture_task)
    monkeypatch.setattr(config_module, "_fetch_normalized_state", crash_refresh)
    headers = build_runtime_headers(container_id="runtime-456", internal_token="secret-token")

    with TestClient(app) as client, pytest.raises(RuntimeError, match="unexpected refresh failure"):
        client.post(
            "/config",
            json={
                "id": "cfg-ac-refresh-crash",
                "config_id": "cfg-ac-refresh-crash",
                "device_id": "device-ac-refresh-crash",
                "device_name": "Crashing AC",
                "device_type": "DEVICE_AIR_CONDITIONER",
                "access_token": "pat-1",
                "country_code": "US",
            },
            headers=headers,
        )

    assert registry.get("cfg-ac-refresh-crash") is None
    assert captured_tasks == []


@pytest.mark.parametrize(
    ("category", "status_code", "action", "retryable"),
    [
        ("invalid_pat", 401, "replace_pat", False),
        ("authorization_required", 403, "reauthorize_thinq_account", False),
        ("invalid_region", 422, "correct_country_code", False),
        ("unsupported_device", 422, "select_supported_device", False),
        ("transient_outage", 503, "retry", True),
        ("rate_limited", 429, "retry_after_backoff", True),
    ],
)
def test_initial_validation_classifies_failure_without_retaining_config(
    monkeypatch,
    category,
    status_code,
    action,
    retryable,
) -> None:
    reset_runtime_state()

    async def fail_validation(**_kwargs):
        raise ThinQClientError(
            "vendor body containing PAT-CANARY",
            category=category,
            retryable=retryable,
        )

    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fail_validation)
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())
    headers = managed_headers()

    with TestClient(app) as client:
        response = client.post(
            "/config",
            json={
                "id": "cfg-invalid",
                "device_id": "device-invalid",
                "device_type": "DEVICE_AIR_CONDITIONER",
                "access_token": "PAT-CANARY",
                "country_code": "US",
            },
            headers=headers,
        )

    assert response.status_code == status_code
    detail = response.json()["detail"]
    assert detail["code"] == category
    assert detail["action"] == action
    assert detail["retryable"] is retryable
    assert "PAT-CANARY" not in response.text
    assert registry.get("cfg-invalid") is None


@pytest.mark.parametrize(
    ("status", "message", "category"),
    [
        (401, "unauthorized", "invalid_pat"),
        (403, "forbidden", "authorization_required"),
        (400, "country region mismatch", "invalid_region"),
        (404, "device not found", "unsupported_device"),
        (429, "too many requests", "rate_limited"),
        (503, "service unavailable", "transient_outage"),
    ],
)
def test_sdk_http_failures_have_stable_lifecycle_classification(
    status,
    message,
    category,
) -> None:
    class VendorError(Exception):
        def __init__(self) -> None:
            super().__init__(message)
            self.status = status

    classified = classify_thinq_error(VendorError())
    assert classified.category == category
    assert message not in str(classified)


def test_failed_pat_replacement_preserves_existing_identity(monkeypatch) -> None:
    reset_runtime_state()

    async def fetch_by_pat(**kwargs):
        if kwargs["access_token"] == "replacement-invalid":
            raise ThinQClientError(
                "invalid token replacement-invalid",
                category="invalid_pat",
                retryable=False,
            )
        return _ac_snapshot()

    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fetch_by_pat)
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())
    headers = managed_headers()
    original = {
        "id": "cfg-stable",
        "config_id": "cfg-stable",
        "device_id": "device-ac-1",
        "device_type": "DEVICE_AIR_CONDITIONER",
        "access_token": "original-valid",
        "country_code": "US",
    }

    with TestClient(app) as client:
        assert client.post("/config", json=original, headers=headers).status_code == 200
        previous = registry.get("cfg-stable")
        response = client.post(
            "/config",
            json={**original, "access_token": "replacement-invalid"},
            headers=headers,
        )

    assert response.status_code == 401
    detail = response.json()["detail"]
    assert detail["reauth_required"] is True
    assert detail["existing_config_preserved"] is True
    assert detail["credential_replacement"] == {
        "endpoint": "/config",
        "config_id": "cfg-stable",
        "field": "access_token",
        "preserves_identity": True,
    }
    assert registry.get("cfg-stable") is previous
    assert credential_store["cfg-stable"] == "original-valid"
    assert "access_token" not in registry.get("cfg-stable")
    assert registry.get("cfg-stable")["device_id"] == "device-ac-1"


def test_recursive_redaction_covers_nested_secrets_and_pii() -> None:
    canary = "PAT-CANARY-DO-NOT-LEAK"
    payload = {
        "access_token": canary,
        "nested": [
            {
                "authorization": f"Bearer {canary}",
                "device_name": "Private Kitchen",
                "message": f"failed for {canary} at owner@example.com from 192.168.1.9",
            }
        ],
        "raw": {"status": {"home_name": "My Home"}},
    }

    sanitized = redact_sensitive(payload, secrets=(canary,))
    rendered = repr(sanitized)
    assert canary not in rendered
    assert "owner@example.com" not in rendered
    assert "192.168.1.9" not in rendered
    assert "Private Kitchen" not in rendered
    assert sanitized["access_token"] == REDACTED
    assert sanitized["raw"] == REDACTED


def test_runtime_surfaces_do_not_expose_config_state_event_or_diagnostic_canaries(
    monkeypatch,
) -> None:
    reset_runtime_state()
    pat = "PAT-RUNTIME-CANARY"
    private_name = "Private Kitchen Canary"

    async def fake_fetch_device_snapshot(**_kwargs):
        snapshot = _ac_snapshot()
        snapshot["device"]["deviceName"] = private_name
        snapshot["status"]["nested"] = {
            "access_token": pat,
            "email": "private@example.com",
            "ip_address": "10.20.30.40",
        }
        return snapshot

    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())
    headers = managed_headers()

    with TestClient(app) as client:
        configured = client.post(
            "/config",
            json={
                "id": "cfg-private",
                "device_id": "device-private",
                "device_name": private_name,
                "device_type": "DEVICE_AIR_CONDITIONER",
                "access_token": pat,
                "country_code": "US",
            },
            headers=headers,
        )
        events = client.get("/events", headers=headers)
        diagnostics = client.get("/diagnostics", headers=headers)

    assert configured.status_code == 200
    assert events.status_code == 200
    assert diagnostics.status_code == 200
    public_and_registry_state = " ".join(
        (
            repr(registry.entries),
            repr(registry.state_snapshots),
            repr(registry.recent_events),
            events.text,
            diagnostics.text,
        )
    )
    assert pat not in public_and_registry_state
    assert private_name not in public_and_registry_state
    assert "private@example.com" not in public_and_registry_state
    assert "10.20.30.40" not in public_and_registry_state
    assert "cfg-private" not in diagnostics.text
    assert "sha256:" in diagnostics.text


@pytest.mark.parametrize("path", ["/discover", "/discovery", "/config", "/config/sync", "/configs/sync"])
def test_first_caller_cannot_claim_unprovisioned_runtime(monkeypatch, path, provider_peer):
    reset_runtime_state()
    monkeypatch.delenv("PIPHI_CONTAINER_ID")
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
    attacker = build_runtime_headers(container_id="rogue", internal_token="rogue-token")
    with TestClient(app) as client:
        for payload in ({"simulation_mode": True}, {"access_token": "peer-token"}):
            response = client.post(path, json=payload, headers=attacker)
            assert response.status_code == 503
        assert client.get("/accounts", headers=attacker).status_code == 503
        assert client.get("/health").status_code == 200
        assert runtime_context.auth.resolve() == ("", "")
        assert not registry.ids() and not credential_store


def test_managed_auth_rejects_invalid_first_caller_duplicates_and_stale_credentials(monkeypatch):
    reset_runtime_state()
    headers = managed_headers()
    with TestClient(app) as client:
        for name, value in headers.items():
            invalid = {**headers, name: "rogue"}
            assert client.post("/discover", headers=invalid, json={}).status_code == 401
            duplicate = [*headers.items(), (name.lower(), value)]
            assert client.get("/accounts", headers=duplicate).status_code == 401
            assert client.get("/accounts", headers={**headers, name: value + ",rogue"}).status_code == 401
        assert client.get("/accounts", headers=headers).status_code == 200
        assert client.get("/accounts?container_id=other", headers=headers).status_code == 401
        duplicate_scope = client.post(
            "/discover",
            headers={**headers, "Content-Type": "application/json"},
            content=b'{"container_id":"other","container_id":"runtime-456"}',
        )
        assert duplicate_scope.status_code == 401
        monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "rotated")
        assert client.get("/accounts", headers=headers).status_code == 401
        current = build_runtime_headers(container_id="runtime-456", internal_token="rotated")
        assert client.get("/accounts", headers=current).status_code == 200
        monkeypatch.delenv("PIPHI_CONTAINER_ID")
        assert client.get("/accounts", headers=current).status_code == 503
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "runtime-456")
        monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
        assert client.get("/accounts", headers=current).status_code == 503


@pytest.mark.parametrize("path", ["/discover", "/discovery", "/config", "/config/sync", "/configs/sync", "/deconfigure"])
def test_managed_scope_rejected_before_provider_io(path, provider_peer, monkeypatch):
    reset_runtime_state()

    async def unexpected(**kwargs):
        raise AssertionError("scope mismatch reached provider")

    monkeypatch.setattr(provider_peer, "discover_devices", unexpected)
    monkeypatch.setattr(provider_peer, "fetch_device_snapshot", unexpected)
    valid = dict(id="cfg", device_id="sim-thinq-ac", device_type="DEVICE_AIR_CONDITIONER",
                 country_code="US", access_token="peer-token")
    with TestClient(app) as client:
        for scope in ({"container_id": "other"}, {"containerId": "other"},
                      {"container_id": "runtime-456", "containerId": "other"}):
            payload = {**valid, **scope}
            if path.endswith("/sync"):
                payload = {"container_id": "runtime-456", "configs": [valid, payload]}
            elif path == "/deconfigure":
                payload = {"config": payload}
            assert client.post(path, headers=managed_headers(), json=payload).status_code == 401
        assert not registry.ids() and not credential_store


def test_matching_scope_aliases_are_valid_per_object(provider_peer, monkeypatch):
    reset_runtime_state()
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **kwargs: _DummyTask())
    scope = {"container_id": "runtime-456", "containerId": "runtime-456"}
    device = {
        **scope, "id": "matched", "device_id": "sim-thinq-ac",
        "device_type": "DEVICE_AIR_CONDITIONER", "country_code": "US", "access_token": "peer-token",
    }
    with TestClient(app) as client:
        response = client.post("/configs/sync", headers=managed_headers(),
                               json={**scope, "configs": [device]})
        assert response.status_code == 200, response.text
        assert registry.get("matched")["container_id"] == "runtime-456"
        assert client.get("/accounts", params=scope, headers=managed_headers()).status_code == 200


@pytest.mark.parametrize("key", ["container_id", "containerId"])
def test_identical_repeated_scope_key_rejected(key):
    reset_runtime_state()
    pair = f'"{key}":"runtime-456"'
    with TestClient(app) as client:
        response = client.post("/discover", headers={**managed_headers(), "Content-Type": "application/json"},
                               content=f'{{"nested":{{{pair},{pair}}}}}')
        assert response.status_code == 401
        assert client.get("/accounts", params=[(key, "runtime-456")] * 2,
                          headers=managed_headers()).status_code == 401


@pytest.mark.parametrize("scope", [
    {"container_id": "other"},
    {"containerId": "other"},
    {"container_id": "runtime-456", "containerId": "other"},
    {"container_id": "runtime-456", "metadata": [{"containerId": "other"}]},
    {"metadata": {"container_id": "other"}},
])
def test_restored_scope_rejected_before_reconciliation(monkeypatch, scope):
    import asyncio
    from unittest.mock import AsyncMock

    from piphi_network_thinqconnect.lib.schemas import RuntimeConfigSnapshot

    reconcile = AsyncMock(side_effect=AssertionError("foreign snapshot reached reconciliation"))
    monkeypatch.setattr(type(config_module.config_sync), "apply_snapshot", reconcile)
    snapshot = RuntimeConfigSnapshot.model_validate({
        "container_id": "runtime-456",
        "configs": [{
            "id": "foreign", **scope, "device_id": "one",
            "device_type": "DEVICE_WASHER", "country_code": "US", "access_token": "peer-token",
        }],
    })
    with pytest.raises(HTTPException) as error:
        asyncio.run(config_module.apply_runtime_config_snapshot(snapshot))
    assert error.value.status_code == 401
    reconcile.assert_not_awaited()


def test_managed_runtime_rejects_takeover_and_protects_deconfigure(
    monkeypatch, provider_peer,
) -> None:
    reset_runtime_state()
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())
    legitimate_headers = managed_headers()
    attacker_headers = build_runtime_headers(
        container_id="runtime-attacker",
        internal_token="attacker-token",
    )
    payload = {
        "id": "cfg-owner",
        "config_id": "cfg-owner",
        "device_id": "sim-thinq-fridge",
        "device_type": "DEVICE_REFRIGERATOR",
        "country_code": "US",
        "access_token": "peer-token",
    }

    with TestClient(app) as client:
        incomplete = client.post(
            "/config",
            json=payload,
            headers={"X-Container-Id": "runtime-456"},
        )
        configured = client.post("/config", json=payload, headers=legitimate_headers)
        takeover = client.post(
            "/config",
            json={**payload, "id": "cfg-attacker", "config_id": "cfg-attacker"},
            headers=attacker_headers,
        )
        unauthenticated_remove = client.post(
            "/deconfigure",
            json={"config": {"id": "cfg-owner"}},
        )
        wrong_remove = client.post(
            "/deconfigure",
            json={"config": {"id": "cfg-owner"}},
            headers=attacker_headers,
        )
        removed = client.post(
            "/deconfigure",
            json={"config": {"id": "cfg-owner"}},
            headers=legitimate_headers,
        )

    assert incomplete.status_code == 401
    assert configured.status_code == 200
    assert takeover.status_code == 401
    assert unauthenticated_remove.status_code == 401
    assert wrong_remove.status_code == 401
    assert registry.get("cfg-attacker") is None
    assert runtime_context.auth.container_id == "runtime-456"
    assert runtime_context.auth.internal_token == "secret-token"
    assert removed.status_code == 200
    assert registry.get("cfg-owner") is None


def test_entities_and_state_include_read_only_device(mock_core, monkeypatch) -> None:
    reset_runtime_state()

    async def fake_fetch_device_snapshot(**_kwargs):
        return _fridge_snapshot()

    monkeypatch.setattr(config_module.telemetry_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.event_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())

    headers = managed_headers()

    with TestClient(app) as client:
        config_response = client.post(
            "/config",
            json={
                "id": "cfg-fridge-1",
                "config_id": "cfg-fridge-1",
                "device_id": "fridge-1",
                "device_name": "Kitchen Fridge",
                "device_type": "DEVICE_REFRIGERATOR",
                "access_token": "pat-1",
                "country_code": "US",
            },
            headers=headers,
        )
        assert config_response.status_code == 200

        entities_response = client.get("/entities", headers=headers)
        assert entities_response.status_code == 200
        entities = entities_response.json()["entities"]
        assert len(entities) == 1
        assert entities[0]["device_type"] == "DEVICE_REFRIGERATOR"
        assert entities[0]["capabilities"] == [
            "appliance_state",
            "door",
            "door_open",
            "filter_life",
            "mode",
            "power",
            "refresh",
            "switch",
            "target_temperature",
        ]
        assert [command["id"] for command in entities[0]["available_commands"]] == [
            "refresh",
            "set_target_temperature",
            "enable_express_mode",
            "disable_express_mode",
            "enable_power_save",
            "disable_power_save",
        ]
        temperature_command = next(
            command for command in entities[0]["available_commands"] if command["id"] == "set_target_temperature"
        )
        assert temperature_command["args_schema"]["temperature"]["minimum"] == 1.0
        assert temperature_command["args_schema"]["temperature"]["maximum"] == 7.0
        assert temperature_command["args_schema"]["temperature"]["unit"] == "°C"
        assert entities[0]["metadata"]["documented_commands"] == [
            "refresh",
            "set_target_temperature",
            "enable_power_save",
            "disable_power_save",
            "enable_eco_friendly",
            "disable_eco_friendly",
            "enable_express_mode",
            "disable_express_mode",
            "enable_express_fridge",
            "disable_express_fridge",
            "enable_rapid_freeze",
            "disable_rapid_freeze",
            "enable_sabbath_mode",
            "disable_sabbath_mode",
        ]
        assert entities[0]["metadata"]["device_profile"]["documented_resources"] == [
            "power_save",
            "eco_friendly",
            "sabbath",
            "refrigeration",
            "water_filter_info",
            "door_status",
            "temperature",
        ]
        assert "door_state" in entities[0]["metadata"]["device_profile"]["documented_properties"]

        unauthenticated_state = client.get("/state", params={"device_id": "fridge-1"})
        state_response = client.get(
            "/state",
            params={"device_id": "fridge-1"},
            headers=headers,
        )
        assert unauthenticated_state.status_code == 401
        assert state_response.status_code == 200
        payload = state_response.json()
        assert payload["state_scope"] == "identity-addressed"
        state = payload["entries"]["cfg-fridge-1"]
        assert state["config_id"] == "cfg-fridge-1"
        assert state["latest_state"]["device_name"] == REDACTED
        assert state["latest_state"]["fresh_air_filter_remain_percent"] == 81


def test_multi_config_refresh_isolates_same_device_config_identities(monkeypatch, provider_peer) -> None:
    reset_runtime_state()
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())
    headers = managed_headers()
    healthy = {
        "id": "cfg-healthy",
        "config_id": "cfg-healthy",
        "device_id": "sim-thinq-ac",
        "device_type": "DEVICE_AIR_CONDITIONER",
        "country_code": "US",
        "access_token": "peer-token",
    }
    offline = {
        "id": "cfg-offline",
        "config_id": "cfg-offline",
        "device_id": "sim-thinq-fridge",
        "device_type": "DEVICE_REFRIGERATOR",
        "country_code": "US",
        "access_token": "peer-token",
    }

    with TestClient(app) as client:
        assert client.post("/config", json=healthy, headers=headers).status_code == 200
        assert client.post("/config", json=offline, headers=headers).status_code == 200

        original_refresh = state_module.trigger_refresh

        async def refresh_with_offline_isolation(device_id: str):
            if device_id == "cfg-offline":
                raise HTTPException(status_code=502, detail="offline")
            return await original_refresh(device_id)

        monkeypatch.setattr(state_module, "trigger_refresh", refresh_with_offline_isolation)
        response = client.get("/state?refresh=true", headers=headers)

    assert response.status_code == 200
    payload = response.json()
    assert set(payload["entries"]) == {"cfg-healthy"}
    assert payload["entries"]["cfg-healthy"]["device_id"] == "sim-thinq-ac"
    assert payload["failures"] == {
        "cfg-offline": {
            "config_id": "cfg-offline",
            "device_id": "sim-thinq-fridge",
            "status_code": 502,
            "available": False,
        }
    }


def test_command_route_rejects_unsupported_command(mock_core, monkeypatch) -> None:
    reset_runtime_state()

    async def fake_fetch_device_snapshot(**_kwargs):
        return _fridge_snapshot()

    monkeypatch.setattr(config_module.telemetry_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.event_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())

    headers = managed_headers()

    with TestClient(app) as client:
        client.post(
            "/config",
            json={
                "id": "cfg-fridge-1",
                "config_id": "cfg-fridge-1",
                "device_id": "fridge-1",
                "device_name": "Kitchen Fridge",
                "device_type": "DEVICE_REFRIGERATOR",
                "access_token": "pat-1",
                "country_code": "US",
            },
            headers=headers,
        )
        response = client.post(
            "/command",
            json={
                "device_id": "fridge-1",
                "command": "turn_on",
                "args": {},
            },
            headers=headers,
        )

    assert response.status_code == 400
    assert "not supported" in response.json()["detail"]


def test_command_route_blocks_mutation_while_reauthentication_is_required(
    monkeypatch,
) -> None:
    reset_runtime_state()
    executed: list[dict] = []

    async def fake_fetch_device_snapshot(**_kwargs):
        return _ac_snapshot()

    async def fake_execute_device_command(**kwargs):
        executed.append(kwargs)
        return {"status": "ok"}

    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    monkeypatch.setattr(config_module.thinq_client, "execute_device_command", fake_execute_device_command)
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())
    headers = managed_headers()

    with TestClient(app) as client:
        assert client.post(
            "/config",
            json={
                "id": "cfg-command-reauth",
                "device_id": "device-ac-1",
                "device_type": "DEVICE_AIR_CONDITIONER",
                "access_token": "pat-1",
                "country_code": "US",
            },
            headers=headers,
        ).status_code == 200
        registry.get("cfg-command-reauth")["lifecycle"] = {
            "status": "reauth_required",
            "reason": "invalid_pat",
        }
        response = client.post(
            "/command",
            json={"device_id": "device-ac-1", "command": "set_mode", "args": {"mode": "COOL"}},
            headers={**headers, "X-PiPhi-Idempotency-Key": "blocked-during-reauth"},
        )

    assert response.status_code == 401
    assert response.json()["detail"]["credential_replacement"]["preserves_identity"] is True
    assert executed == []


def test_live_command_route_blocks_unverified_refrigerator_control(mock_core, monkeypatch) -> None:
    reset_runtime_state()
    executed: list[dict] = []

    async def fake_fetch_device_snapshot(**_kwargs):
        return _fridge_snapshot()

    async def fake_execute_device_command(**kwargs):
        executed.append(kwargs)
        return {"status": "ok", "control_method": kwargs["control_method"]}

    monkeypatch.setattr(config_module.telemetry_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.event_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    monkeypatch.setattr(config_module.thinq_client, "execute_device_command", fake_execute_device_command)
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())

    headers = managed_headers()

    with TestClient(app) as client:
        config_response = client.post(
            "/config",
            json={
                "id": "cfg-fridge-1",
                "config_id": "cfg-fridge-1",
                "device_id": "fridge-1",
                "device_name": "Kitchen Fridge",
                "device_type": "DEVICE_REFRIGERATOR",
                "access_token": "pat-1",
                "country_code": "US",
            },
            headers=headers,
        )
        assert config_response.status_code == 200

        headers["X-PiPhi-Idempotency-Key"] = "thinq-action-idempotency-1"
        response = client.post(
            "/command",
            json={
                "device_id": "fridge-1",
                "command": "enable_express_mode",
                "args": {},
            },
            headers=headers,
        )
        replay = client.post(
            "/command",
            json={
                "device_id": "fridge-1",
                "command": "enable_express_mode",
                "args": {},
            },
            headers=headers,
        )

    assert response.status_code == 409
    assert replay.status_code == 409
    assert response.json()["detail"]["code"] == "live_write_unverified"
    assert executed == []


def test_live_command_route_blocks_unverified_profile_mapped_control(mock_core, monkeypatch) -> None:
    reset_runtime_state()
    executed: list[dict] = []

    async def fake_fetch_device_snapshot(**_kwargs):
        return _ac_snapshot()

    async def fake_execute_device_command(**kwargs):
        executed.append(kwargs)
        return {"status": "ok", "control_method": kwargs["control_method"]}

    monkeypatch.setattr(config_module.telemetry_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.event_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    monkeypatch.setattr(config_module.thinq_client, "execute_device_command", fake_execute_device_command)
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())

    headers = managed_headers()

    with TestClient(app) as client:
        config_response = client.post(
            "/config",
            json={
                "id": "cfg-ac-1",
                "config_id": "cfg-ac-1",
                "device_id": "device-ac-1",
                "device_name": "Living Room AC",
                "device_type": "DEVICE_AIR_CONDITIONER",
                "access_token": "pat-1",
                "country_code": "US",
            },
            headers=headers,
        )
        assert config_response.status_code == 200

        missing_auth = client.post(
            "/command",
            json={
                "device_id": "device-ac-1",
                "command": "set_mode",
                "args": {"mode": "HEAT"},
            },
        )
        wrong_auth = client.post(
            "/command",
            json={
                "device_id": "device-ac-1",
                "command": "set_mode",
                "args": {"mode": "HEAT"},
            },
            headers=build_runtime_headers(
                container_id="runtime-456",
                internal_token="wrong-token",
            ),
        )
        assert executed == []
        response = client.post(
            "/command",
            json={
                "device_id": "device-ac-1",
                "command": "set_mode",
                "args": {"mode": "HEAT"},
            },
            headers={**headers, "X-PiPhi-Idempotency-Key": "authenticated-mode"},
        )

    assert missing_auth.status_code == 401
    assert wrong_auth.status_code == 401
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "live_write_unverified"
    assert executed == []


@pytest.mark.parametrize(
    ("args", "detail"),
    [
        ({}, "Missing required argument"),
        ({"temperature": 15}, "must be at least 16"),
        ({"temperature": 31}, "must be at most 30"),
        ({"temperature": "24"}, "must be a number"),
        ({"temperature": 24, "surprise": True}, "Unknown argument"),
    ],
)
def test_command_route_rejects_invalid_negotiated_args_without_mutation(
    mock_core,
    monkeypatch,
    args,
    detail,
) -> None:
    reset_runtime_state()
    executed: list[dict] = []

    async def fake_fetch_device_snapshot(**_kwargs):
        return _ac_snapshot()

    async def fake_execute_device_command(**kwargs):
        executed.append(kwargs)
        return {"status": "ok"}

    monkeypatch.setattr(config_module.telemetry_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.event_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    monkeypatch.setattr(config_module.thinq_client, "execute_device_command", fake_execute_device_command)
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())

    headers = managed_headers()

    with TestClient(app) as client:
        configured = client.post(
            "/config",
            json={
                "id": "cfg-ac-safe",
                "config_id": "cfg-ac-safe",
                "device_id": "device-ac-1",
                "device_name": "Living Room AC",
                "device_type": "DEVICE_AIR_CONDITIONER",
                "access_token": "pat-1",
                "country_code": "US",
            },
            headers=headers,
        )
        assert configured.status_code == 200
        before = deepcopy(registry.get("cfg-ac-safe")["latest_state"])
        response = client.post(
            "/command",
            json={
                "device_id": "device-ac-1",
                "command": "set_target_temperature",
                "args": args,
            },
            headers={**headers, "X-PiPhi-Idempotency-Key": f"invalid-{detail}-{args!r}"},
        )
        after = registry.get("cfg-ac-safe")["latest_state"]

    assert response.status_code == 400
    assert detail in response.json()["detail"]
    assert executed == []
    assert after == before


@pytest.mark.parametrize(
    "bounds",
    [
        {"minimum": None, "maximum": 30},
        {"minimum": "16", "maximum": 30},
        {"minimum": math.nan, "maximum": 30},
        {"minimum": 16, "maximum": math.inf},
        {"minimum": 30, "maximum": 16},
    ],
)
def test_temperature_command_rejects_invalid_negotiated_bounds_without_mutation(
    mock_core,
    monkeypatch,
    bounds,
) -> None:
    reset_runtime_state()
    executed: list[dict] = []

    async def fake_fetch_device_snapshot(**_kwargs):
        snapshot = _ac_snapshot()
        temperature = snapshot["available_controls"][2]["parameters"][0]
        temperature["min"] = bounds["minimum"]
        temperature["max"] = bounds["maximum"]
        return snapshot

    async def fake_execute_device_command(**kwargs):
        executed.append(kwargs)
        return {"status": "ok"}

    monkeypatch.setattr(config_module.telemetry_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.event_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    monkeypatch.setattr(config_module.thinq_client, "execute_device_command", fake_execute_device_command)
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())
    headers = managed_headers()

    with TestClient(app) as client:
        configured = client.post(
            "/config",
            json={
                "id": "cfg-ac-bounds",
                "device_id": "device-ac-1",
                "device_type": "DEVICE_AIR_CONDITIONER",
                "access_token": "pat-1",
                "country_code": "US",
            },
            headers=headers,
        )
        assert configured.status_code == 200
        before = deepcopy(registry.get("cfg-ac-bounds")["latest_state"])
        response = client.post(
            "/command",
            json={
                "device_id": "device-ac-1",
                "command": "set_target_temperature",
                "args": {"temperature": 25},
            },
            headers={**headers, "X-PiPhi-Idempotency-Key": f"bounds-{bounds!r}"},
        )
        after = registry.get("cfg-ac-bounds")["latest_state"]

    assert response.status_code == 400
    assert "negotiated safety contract is invalid" in response.json()["detail"]
    assert executed == []
    assert after == before


@pytest.mark.parametrize(
    ("schema", "args"),
    [
        ({}, {}),
        ({"temperature": "not-an-object"}, {}),
        (
            {
                "temperature": {
                    "type": "string",
                    "required": True,
                    "minimum": 16,
                    "maximum": 30,
                }
            },
            {"temperature": "25"},
        ),
    ],
)
def test_temperature_command_rejects_invalid_schema_shapes_without_mutation(
    mock_core,
    monkeypatch,
    schema,
    args,
) -> None:
    reset_runtime_state()
    executed: list[dict] = []

    async def fake_fetch_device_snapshot(**_kwargs):
        return _ac_snapshot()

    async def fake_execute_device_command(**kwargs):
        executed.append(kwargs)
        return {"status": "ok"}

    monkeypatch.setattr(config_module.telemetry_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.event_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    monkeypatch.setattr(config_module.thinq_client, "execute_device_command", fake_execute_device_command)
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())
    headers = managed_headers()

    with TestClient(app) as client:
        configured = client.post(
            "/config",
            json={
                "id": "cfg-ac-schema",
                "device_id": "device-ac-1",
                "device_type": "DEVICE_AIR_CONDITIONER",
                "access_token": "pat-1",
                "country_code": "US",
            },
            headers=headers,
        )
        assert configured.status_code == 200
        state = registry.get("cfg-ac-schema")["latest_state"]
        command = next(
            item
            for item in state["available_commands"]
            if item["id"] == "set_target_temperature"
        )
        command["args_schema"] = schema
        before = deepcopy(state)
        response = client.post(
            "/command",
            json={
                "device_id": "device-ac-1",
                "command": "set_target_temperature",
                "args": args,
            },
            headers={**headers, "X-PiPhi-Idempotency-Key": f"schema-{schema!r}"},
        )
        after = registry.get("cfg-ac-schema")["latest_state"]

    assert response.status_code == 400
    assert "negotiated safety contract is invalid" in response.json()["detail"]
    assert executed == []
    assert after == before


@pytest.mark.parametrize(
    ("schema", "value", "detail"),
    [
        ({"type": "string", "required": True, "options": ["COOL", "HEAT"]}, "DRY", "must be one of"),
        ({"type": "integer", "required": True}, 1.5, "must be an integer"),
        ({"type": "boolean", "required": True}, "true", "must be a boolean"),
        ({"type": "string", "required": True}, 42, "must be a string"),
        ({"type": "string", "required": True, "options": [1]}, 1, "must be a string"),
        ({"type": "number", "required": True}, 10**1000, "must be finite"),
    ],
)
def test_command_route_rejects_each_negotiated_type_without_mutation(
    mock_core,
    monkeypatch,
    schema,
    value,
    detail,
) -> None:
    reset_runtime_state()
    executed: list[dict] = []

    async def fake_fetch_device_snapshot(**_kwargs):
        return _ac_snapshot()

    async def fake_execute_device_command(**kwargs):
        executed.append(kwargs)
        return {"status": "ok"}

    monkeypatch.setattr(config_module.telemetry_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.event_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    monkeypatch.setattr(config_module.thinq_client, "execute_device_command", fake_execute_device_command)
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())
    headers = managed_headers()

    with TestClient(app) as client:
        configured = client.post(
            "/config",
            json={
                "id": "cfg-ac-types",
                "device_id": "device-ac-1",
                "device_type": "DEVICE_AIR_CONDITIONER",
                "access_token": "pat-1",
                "country_code": "US",
            },
            headers=headers,
        )
        assert configured.status_code == 200
        state = registry.get("cfg-ac-types")["latest_state"]
        command = next(item for item in state["available_commands"] if item["id"] == "set_mode")
        command["args_schema"] = {"mode": schema}
        before = deepcopy(state)
        response = client.post(
            "/command",
            json={"device_id": "device-ac-1", "command": "set_mode", "args": {"mode": value}},
            headers={**headers, "X-PiPhi-Idempotency-Key": f"types-{detail}"},
        )
        after = registry.get("cfg-ac-types")["latest_state"]

    assert response.status_code == 400
    assert detail in response.json()["detail"]
    assert executed == []
    assert after == before


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
def test_command_route_rejects_non_finite_json_numbers_without_mutation(
    mock_core,
    monkeypatch,
    token,
) -> None:
    reset_runtime_state()
    executed: list[dict] = []

    async def fake_fetch_device_snapshot(**_kwargs):
        return _ac_snapshot()

    async def fake_execute_device_command(**kwargs):
        executed.append(kwargs)
        return {"status": "ok"}

    monkeypatch.setattr(config_module.telemetry_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.event_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    monkeypatch.setattr(config_module.thinq_client, "execute_device_command", fake_execute_device_command)
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())
    headers = managed_headers()

    with TestClient(app) as client:
        configured = client.post(
            "/config",
            json={
                "id": "cfg-ac-finite",
                "device_id": "device-ac-1",
                "device_type": "DEVICE_AIR_CONDITIONER",
                "access_token": "pat-1",
                "country_code": "US",
            },
            headers=headers,
        )
        assert configured.status_code == 200
        state = registry.get("cfg-ac-finite")["latest_state"]
        command = next(item for item in state["available_commands"] if item["id"] == "set_mode")
        command["args_schema"] = {"mode": {"type": "number", "required": True}}
        before = deepcopy(state)
        response = client.post(
            "/command",
            content=(
                '{"device_id":"device-ac-1","command":"set_mode",'
                f'"args":{{"mode":{token}}}}}'
            ),
            headers={
                **headers,
                "Content-Type": "application/json",
                "X-PiPhi-Idempotency-Key": f"finite-{token}",
            },
        )
        after = registry.get("cfg-ac-finite")["latest_state"]

    assert response.status_code == 400
    assert "must be finite" in response.json()["detail"]
    assert executed == []
    assert after == before


def test_command_route_blocks_in_range_temperature_even_with_legacy_state(provider_peer) -> None:
    reset_runtime_state()
    headers = managed_headers()

    with TestClient(app) as client:
        configured = client.post(
            "/config",
            json={
                "id": "cfg-sim-ac",
                "config_id": "cfg-sim-ac",
                "device_id": "sim-thinq-ac",
                "device_name": "Simulated Living Room AC",
                "device_type": "DEVICE_AIR_CONDITIONER",
                "country_code": "US",
                "access_token": "peer-token",
            },
            headers=headers,
        )
        assert configured.status_code == 200
        entry = registry.get("cfg-sim-ac")
        entry["simulation_mode"] = True
        entry["latest_state"]["control_mapping_certification"] = "thinqconnect-sdk-1.0.14-simulator-v1"
        response = client.post(
            "/command",
            json={
                "device_id": "sim-thinq-ac",
                "command": "set_target_temperature",
                "args": {"temperature": 25},
            },
            headers={**headers, "X-PiPhi-Idempotency-Key": "valid-temperature-25"},
        )
        readback = client.get(
            "/state",
            params={"device_id": "sim-thinq-ac", "refresh": "true"},
            headers=headers,
        )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "live_write_unverified"
    assert readback.status_code == 200
    assert (
        readback.json()["entries"]["cfg-sim-ac"]["latest_state"]["target_temperature_c"]
        == 22
    )


def test_entities_expose_documented_profile_for_device_type(mock_core, monkeypatch) -> None:
    reset_runtime_state()

    async def fake_fetch_device_snapshot(**_kwargs):
        return _ac_snapshot()

    monkeypatch.setattr(config_module.telemetry_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.event_client, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(config_module.thinq_client, "fetch_device_snapshot", fake_fetch_device_snapshot)
    monkeypatch.setattr(config_module, "start_device_poll_task", lambda **_kwargs: _DummyTask())

    headers = managed_headers()

    with TestClient(app) as client:
        config_response = client.post(
            "/config",
            json={
                "id": "cfg-ac-1",
                "config_id": "cfg-ac-1",
                "device_id": "device-ac-1",
                "device_name": "Living Room AC",
                "device_type": "DEVICE_AIR_CONDITIONER",
                "access_token": "pat-1",
                "country_code": "US",
            },
            headers=headers,
        )
        assert config_response.status_code == 200

        entities_response = client.get("/entities", headers=headers)
        assert entities_response.status_code == 200
        entity = entities_response.json()["entities"][0]

    assert entity["entity_type"] == "thermostat"
    assert entity["capabilities"] == [
        "brightness",
        "fan_speed",
        "filter_life",
        "humidity",
        "mode",
        "pm1",
        "pm10",
        "pm2",
        "refresh",
        "switch",
        "target_temperature",
        "temperature",
    ]
    assert entity["metadata"]["documented_commands"] == [
        "refresh",
        "turn_on",
        "turn_off",
        "toggle",
        "set_mode",
        "set_target_temperature",
        "set_fan_speed",
        "set_brightness",
    ]
    assert entity["metadata"]["device_profile"]["documented_resources"] == [
        "operation",
        "temperature",
        "air_flow",
        "air_quality_sensor",
        "filter_info",
        "display",
        "wind_direction",
    ]
    assert "current_temperature_c" in entity["metadata"]["device_profile"]["documented_properties"]
    assert entity["available_commands"][0]["id"] == "refresh"


def test_command_catalog_infers_numeric_enum_type() -> None:
    commands, _mapping = build_command_catalog(
        device_type="DEVICE_AIR_CONDITIONER",
        capabilities=["fan_speed"],
        available_controls=[
            {
                "method": "set_fan_speed",
                "parameters": [{"name": "fan_speed", "options": [1, 2, 3, 4]}],
            }
        ],
    )

    fan_speed = next(command for command in commands if command["id"] == "set_fan_speed")
    assert fan_speed["args_schema"]["speed"]["type"] == "integer"
    assert fan_speed["args_schema"]["speed"]["options"] == [1, 2, 3, 4]
