from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest
from fastapi import HTTPException

from piphi_network_i2c import main, sensors, state

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.usefixtures("synthetic_backend")


def test_bus_operations_at_different_addresses_and_scan_are_serialized() -> None:
    configs = [
        sensors.SensorConfig(adapter="mock", adapter_id="display-one", address=0x76),
        sensors.SensorConfig(adapter="mock", adapter_id="display-two", address=0x77),
        sensors.SensorConfig(adapter="mock", adapter_id="display-scan", address=None, allow_scan=True),
    ]
    active = 0
    maximum = 0
    guard = threading.Lock()

    def operation(_config):
        nonlocal active, maximum
        with guard:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.02)
        with guard:
            active -= 1

    threads = [
        threading.Thread(target=sensors.run_serialized, args=(config, operation))
        for config in configs
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert maximum == 1


def test_canonical_target_key_ignores_caller_display_identity() -> None:
    first = sensors.SensorConfig(adapter="linux_i2c", bus=1, address=0x76, adapter_id="display-one")
    second = sensors.SensorConfig(adapter="linux_i2c", bus=1, address=0x76, adapter_id="display-two")

    assert sensors.target_key(first) == sensors.target_key(second)
    assert sensors.target_key(
        sensors.SensorConfig(adapter="mock", sensor_model="bme280", adapter_id="display-one")
    ) == sensors.target_key(
        sensors.SensorConfig(
            adapter="mock", sensor_model="bme280", address=0x76, adapter_id="display-two"
        )
    )


def test_concurrent_duplicate_claims_with_different_display_ids_allow_one(
    synthetic_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PIPHI_ALLOW_MOCK_HARDWARE", "true")
    state.registry.entries.clear()
    state.registry.state_snapshots.clear()
    configs = [
        state.I2CSensorRuntimeConfig(
            id="claim-one", adapter="mock", adapter_id="display-one", sensor_model="bme280"
        ),
        state.I2CSensorRuntimeConfig(
            id="claim-two", adapter="mock", adapter_id="display-two", address="0x76", sensor_model="bme680"
        ),
    ]

    reads = 0

    def read_once(config):
        nonlocal reads
        reads += 1
        return synthetic_backend(config)

    monkeypatch.setattr(state, "read_state", read_once)

    async def apply_both():
        return await asyncio.gather(*(state.apply_config(config) for config in configs), return_exceptions=True)

    results = asyncio.run(apply_both())

    conflicts = [result for result in results if isinstance(result, HTTPException) and result.status_code == 409]
    assert len(conflicts) == 1
    assert reads == 1
    assert len(state.registry.entries) == 1
    state.registry.entries.clear()
    state.registry.state_snapshots.clear()


def test_operation_deadline_and_queue_saturation(monkeypatch: pytest.MonkeyPatch) -> None:
    config = sensors.SensorConfig(adapter="mock")
    monkeypatch.setattr(state, "OPERATION_TIMEOUT_SECONDS", 0.01)
    with pytest.raises(TimeoutError, match="service deadline"):
        asyncio.run(state.run_hardware_operation(config, lambda _config: time.sleep(0.05)))
    acquired = [state._operation_slots.acquire(timeout=1) for _ in range(8)]
    try:
        with pytest.raises(RuntimeError, match="queue is full"):
            asyncio.run(state.run_hardware_operation(config, lambda _config: None))
    finally:
        for did_acquire in acquired:
            if did_acquire:
                state._operation_slots.release()


@pytest.mark.parametrize(
    ("error", "classification"),
    [(PermissionError(), "permission_denied"), (FileNotFoundError(), "unavailable"), (BlockingIOError(), "busy_or_driver_owned")],
)
def test_error_classification_is_privacy_safe(error: BaseException, classification: str) -> None:
    assert state.classify_hardware_error(error) == classification
    payload = state.unavailable_state(error, previous={"connected": True})
    assert payload == {"connected": False, "availability": "stale", "stale": True, "error_class": classification}


def test_diagnostics_redact_paths_ids_and_raw_adapter_identity() -> None:
    diagnostics = state.diagnostics_payload()
    encoded = repr(diagnostics)
    assert "active_config_ids" not in encoded
    assert "device_nodes" not in encoded
    assert "/dev/" not in encoded


@pytest.mark.parametrize(
    "allocated,legacy,expected",
    [("49123", "3674", 49123), (None, "41001", 41001), (None, None, 3674)],
)
def test_server_prefers_core_port(monkeypatch, allocated, legacy, expected) -> None:
    for key, value in (("PORT", allocated), ("PIPHI_I2C_PORT", legacy)):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    ports = []
    monkeypatch.setattr(main.uvicorn, "run", lambda app, **kwargs: ports.append(kwargs["port"]))
    main.main()
    assert ports == [expected]


@pytest.mark.parametrize("mode,network,expected", [
    ("managed", "host", "127.0.0.1"),
    ("managed", "bridge", "0.0.0.0"),
    ("managed", "", "0.0.0.0"),
    ("standalone", "host", "0.0.0.0"),
])
def test_listener_address(monkeypatch, mode, network, expected) -> None:
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", mode)
    monkeypatch.setenv("PIPHI_RUNTIME_NETWORK_MODE", network)
    monkeypatch.setenv("PORT", "0")
    startup = main.uvicorn.Server.startup
    addresses = []

    async def observe(server, sockets=None):
        await startup(server, sockets=sockets)
        addresses.extend(sock.getsockname()[0] for listener in server.servers for sock in listener.sockets)
        server.should_exit = True

    monkeypatch.setattr(main.uvicorn.Server, "startup", observe)
    main.main()
    assert addresses == [expected]


def test_blocked_manifest_has_no_adapter_or_host_hardware_requests() -> None:
    container = state.MANIFEST["runtime"]["linux"]["container"]
    discovery_inputs = state.MANIFEST["runtime"]["linux"]["discovery"]["inputs"]

    assert container["ports"] == [{"container": 3674, "protocol": "tcp"}]
    assert not container.get("devices")
    assert "group_add" not in container
    assert discovery_inputs == []
    adapter_field = next(field for field in state.UI_CONFIG_SCHEMA["fields"] if field["name"] == "adapter")
    assert adapter_field["options"] == []
    assert "default" not in adapter_field
    assert state.MANIFEST["runtime_contract"] == {
        "version": 1,
        "port_binding": "core_allocated",
        "port_env": "PORT",
    }


def test_image_declares_release_provenance_and_non_root_user() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()

    assert 'org.opencontainers.image.source="${SOURCE_REPOSITORY}"' in dockerfile
    assert 'org.opencontainers.image.revision="${SOURCE_REVISION}"' in dockerfile
    assert 'org.opencontainers.image.version="${RELEASE_VERSION}"' in dockerfile
    assert "USER piphi" in dockerfile
