from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from piphi_runtime_testkit_python import (
    ConformanceProfile,
    RuntimeHarness,
    assert_command_failure,
    assert_command_success,
    assert_config_sync_response,
    assert_cross_contract,
    assert_entities_response,
    assert_event_payload,
    assert_state_refresh_response,
    assert_telemetry_payload,
    build_command_payload,
    build_config_payload,
    build_config_snapshot,
    build_core_config_row,
    build_runtime_headers,
)

from piphi_network_shelly import state
from piphi_network_shelly.app import create_app
from piphi_network_shelly.main import app

PACKAGE_ROOT = Path(__file__).parents[1]
CONTAINER_ID = "shelly-container"
INTERNAL_TOKEN = "runtime-secret"
CONFIG_ID = "shelly-test"
DEVICE_ID = "shelly-aabbccddeeff"


def shelly_config(*, password: str | None = None) -> dict[str, object]:
    extra: dict[str, object] = {
        "host": "192.168.1.20",
        "allowed_switches": [0],
    }
    if password is not None:
        extra["password"] = password
    return build_config_payload(
        config_id=CONFIG_ID,
        device_id="ignored-host-identity",
        container_id=CONTAINER_ID,
        integration_id="piphi-network-shelly",
        extra=extra,
    )


def runtime_headers() -> dict[str, str]:
    return build_runtime_headers(
        container_id=CONTAINER_ID,
        internal_token=INTERNAL_TOKEN,
    )


def configure_managed_runtime(monkeypatch: pytest.MonkeyPatch, mock_core) -> None:
    monkeypatch.setenv("PIPHI_CONTAINER_ID", CONTAINER_ID)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", INTERNAL_TOKEN)
    monkeypatch.setenv("PIPHI_CORE_BASE_URL", mock_core.base_url)
    mock_core.expect_runtime_auth(
        container_id=CONTAINER_ID,
        internal_token=INTERNAL_TOKEN,
    )


def switch_command(*, on: bool = False, key: str = "switch-command"):
    return build_command_payload(
        command="set_switch",
        config_id=CONFIG_ID,
        device_id=DEVICE_ID,
        entity_id=f"{DEVICE_ID}:switch:0",
        capability_id="action.set_switch",
        args={"channel": 0, "on": on},
        idempotency_key=key,
    )


@pytest.mark.anyio
async def test_actuator_profile_and_runtime_auth_enforcement(
    fake_clients,
    mock_core,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_managed_runtime(monkeypatch, mock_core)
    command = switch_command(key="actuator-profile")

    async with RuntimeHarness.for_asgi(app, headers=runtime_headers()) as harness:
        report = await harness.run_profile(
            ConformanceProfile.ACTUATOR,
            config=shelly_config(),
            command=command,
        )
        report.assert_passed()
        wrong_token = await harness.request(
            "GET",
            "/entities",
            headers={"X-PiPhi-Integration-Token": "wrong-token"},
        )
        assert wrong_token.status_code == 401
        wrong_scope = shelly_config()
        wrong_scope["container_id"] = "different-container"
        assert (await harness.configure(wrong_scope)).status_code == 401

    assert fake_clients[0].writes == [(0, False)]


@pytest.mark.anyio
async def test_strict_entities_state_refresh_and_config_sync_deletion(
    fake_clients,
    mock_core,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_managed_runtime(monkeypatch, mock_core)
    config = shelly_config()

    async with RuntimeHarness.for_asgi(app, headers=runtime_headers()) as harness:
        configured = await harness.configure(config)
        assert configured.status_code == 200

        entities = await harness.entities()
        assert_entities_response(
            entities.json,
            strict=True,
            expected_config_ids={CONFIG_ID},
        )

        refreshed = await harness.request(
            "GET",
            "/state",
            params={"refresh": "true", "refresh_request_id": "refresh-1"},
        )
        assert refreshed.status_code == 200
        assert_state_refresh_response(refreshed.json, request_id="refresh-1")
        assert fake_clients[0].snapshot_count >= 2

        synced = await harness.sync(
            build_config_snapshot(
                configs=[config],
                container_id=CONTAINER_ID,
                integration_id="piphi-network-shelly",
                generation=7,
            )
        )
        assert_config_sync_response(
            synced.json,
            generation=7,
            active_config_ids={CONFIG_ID},
        )

        removed = await harness.sync(
            build_config_snapshot(
                configs=[],
                container_id=CONTAINER_ID,
                integration_id="piphi-network-shelly",
                generation=8,
                deleted_config_ids=[CONFIG_ID],
            )
        )
        assert_config_sync_response(
            removed.json,
            generation=8,
            active_config_ids=set(),
            removed_config_ids={CONFIG_ID},
        )
        assert (await harness.entities()).json["entities"] == []
        assert fake_clients[-1].closed is True


@pytest.mark.anyio
async def test_restorable_profile_rehydrates_from_authenticated_core(
    fake_clients,
    mock_core,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_managed_runtime(monkeypatch, mock_core)
    config = shelly_config()
    mock_core.set_runtime_config_rows(
        [
            build_core_config_row(
                config_id=CONFIG_ID,
                container_id=CONTAINER_ID,
                integration_id="piphi-network-shelly",
                config_data=config,
            )
        ]
    )

    def process_factory():
        # ASGI restart keeps imported modules alive; clear process-local data so the
        # next lifespan can only recover the device by fetching Core's snapshot.
        state.registry.entries.clear()
        state.registry.state_snapshots.clear()
        state.registry.recent_events.clear()
        state.runtime.process_state.current_generation = None
        return create_app()

    snapshot = build_config_snapshot(
        configs=[config],
        container_id=CONTAINER_ID,
        integration_id="piphi-network-shelly",
        generation=11,
    )
    async with RuntimeHarness.for_asgi(process_factory, headers=runtime_headers()) as harness:
        report = await harness.run_profile(
            ConformanceProfile.RESTORABLE,
            config=config,
            snapshot=snapshot,
        )
        report.assert_passed()

    assert len(mock_core.runtime_config_requests) >= 2
    assert all(request.authorized for request in mock_core.runtime_config_requests)


@pytest.mark.anyio
async def test_command_replay_rejections_and_unknown_write_outcome(
    fake_clients,
    mock_core,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_managed_runtime(monkeypatch, mock_core)

    async with RuntimeHarness.for_asgi(app, headers=runtime_headers()) as harness:
        assert (await harness.configure(shelly_config())).status_code == 200

        first, replay = await harness.command_replay(
            switch_command(on=False, key="same-switch-write")
        )
        assert_command_success(first.json, replayed=False)
        assert_command_success(replay.json, replayed=True)
        assert fake_clients[0].writes == [(0, False)]

        unsupported = switch_command(key="unsupported-capability")
        unsupported.json["capability"] = "action.factory_reset"
        rejected = await harness.assert_command_rejected(unsupported)
        assert rejected.status_code == 400

        wrong_target = build_command_payload(
            command="refresh",
            config_id="missing-config",
            device_id="missing-device",
            capability_id="device.refresh",
            idempotency_key="wrong-target",
        )
        missing = await harness.command(wrong_target)
        assert_command_failure(missing.json, retryable=False)

        fake_clients[0].fail_snapshot = True
        uncertain = await harness.command(
            switch_command(on=True, key="uncertain-switch-write")
        )
        assert_command_failure(
            uncertain.json,
            retryable=False,
            unknown_outcome=True,
        )

        fake_clients[0].fail_snapshot = False
        writes_before_restart = len(fake_clients[0].writes)
        first_after_write, replay_after_restart = await harness.command_restart_replay(
            switch_command(on=False, key="restart-persistent-switch")
        )
        assert_command_success(first_after_write.json, replayed=False)
        assert_command_success(replay_after_restart.json, replayed=True)
        assert len(fake_clients[0].writes) == writes_before_restart + 1


@pytest.mark.anyio
async def test_outbound_core_contracts_and_cross_contract_consistency(
    fake_clients_with_delivery,
    mock_core,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_canary = "never-leak-this-password"
    configure_managed_runtime(monkeypatch, mock_core)
    monkeypatch.setattr(state.telemetry, "core_base_url", mock_core.base_url)
    monkeypatch.setattr(state.starter.event_client, "core_base_url", mock_core.base_url)

    async with RuntimeHarness.for_asgi(app, headers=runtime_headers()) as harness:
        assert (
            await harness.configure(shelly_config(password=secret_canary))
        ).status_code == 200

        telemetry_request = (
            await asyncio.to_thread(
                mock_core.wait_for_telemetry,
                device_id=DEVICE_ID,
                timeout=2,
            )
        )[0]
        telemetry_payload = assert_telemetry_payload(
            telemetry_request.json_body,
            headers=telemetry_request.headers,
            secret_canary=secret_canary,
        )

        fake_clients_with_delivery[0].emit(
            "NotifyEvent",
            {
                "events": [
                    {"component": "input:0", "event": "single_push", "ts": 1.0}
                ]
            },
        )
        event_request = (
            await asyncio.to_thread(
                mock_core.wait_for_event,
                event_type="shelly.input.event",
                timeout=2,
            )
        )[0]
        event_payload = assert_event_payload(
            event_request.json_body,
            headers=event_request.headers,
            secret_canary=secret_canary,
        )

        refresh = build_command_payload(
            command="refresh",
            config_id=CONFIG_ID,
            device_id=DEVICE_ID,
            capability_id="device.refresh",
            idempotency_key="cross-contract-refresh",
        )
        assert_command_success((await harness.command(refresh)).json)
        assert_command_success(
            (await harness.command(switch_command(key="cross-contract-switch"))).json
        )

        entities = (await harness.entities()).json
        manifest = json.loads((PACKAGE_ROOT / "manifest.json").read_text())
        behaviors = json.loads((PACKAGE_ROOT / "src" / "behaviors.json").read_text())
        assert_cross_contract(
            manifest=manifest,
            runtime_entities=entities,
            behaviors=behaviors,
            exercised_commands={"refresh", "set_switch"},
            captured_event_types={event_payload["type"]},
            telemetry_samples=[telemetry_payload],
            # This condition is entity-scoped nested state, not a flat device metric;
            # its concrete `on` value is asserted below instead of falsely flattening it.
            dynamic_condition_ids={"switch_is_on"},
        )
        runtime_state = (await harness.state()).json
        components = runtime_state["entries"][CONFIG_ID]["latest_state"]["components"]
        assert next(item for item in components if item["key"] == "switch:0")["on"] is False


@pytest.mark.anyio
async def test_production_routes_fail_closed_without_runtime_auth(monkeypatch) -> None:
    monkeypatch.setenv("PIPHI_ENV", "production")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/entities")).status_code == 503
        assert (await client.get("/diagnostics")).status_code == 503


@pytest.mark.anyio
async def test_manual_discovery_diagnostics_events_and_negative_commands() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        discovered = await client.post(
            "/discover", json={"inputs": {"host": "192.168.1.50", "port": 80}}
        )
        assert discovered.status_code == 200
        assert "192.168.1.50" in discovered.text
        assert (await client.get("/ui-config")).status_code == 200
        assert (await client.get("/events")).status_code == 200
        assert (await client.get("/diagnostics")).status_code == 200
        assert (await client.post("/command", json={})).status_code == 400
        assert (
            await client.post("/command", json={"command": "Shelly.FactoryReset"})
        ).status_code == 400
