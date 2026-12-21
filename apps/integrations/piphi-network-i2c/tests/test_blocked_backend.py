from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from piphi_network_i2c import create_app, main, sensors, state


@pytest.fixture(autouse=True)
def legacy_environment(monkeypatch):
    monkeypatch.delenv("PIPHI_CONTAINER_ID", raising=False)
    monkeypatch.setenv("PIPHI_ALLOW_MOCK_HARDWARE", "true")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-only")
    monkeypatch.setattr(state, "schedule_state_telemetry", lambda *_: None)
    state.registry.entries.clear()
    state.registry.state_snapshots.clear()
    yield
    state.registry.entries.clear()
    state.registry.state_snapshots.clear()


def test_launch_fails_before_binding(monkeypatch):
    monkeypatch.setattr(main.uvicorn, "run", lambda *_args, **_kwargs: pytest.fail("bound listener"))
    with pytest.raises(RuntimeError, match="not implemented"):
        main.main()
    with pytest.raises(RuntimeError, match="not implemented"), TestClient(create_app()):
        pytest.fail("ASGI started")


@pytest.mark.parametrize("operation", [sensors.read_state, sensors.discover_devices])
def test_no_legacy_samples(operation):
    with pytest.raises(RuntimeError, match="not implemented"):
        operation(sensors.SensorConfig(adapter="mock", address=0x76))


def test_unavailable_routes_and_targeted_removal(monkeypatch):
    client = TestClient(create_app(), headers={"X-PiPhi-Integration-Token": "test-only"})
    assert client.get("/health").status_code == 503
    assert not client.get("/entities").json()["entities"]
    assert client.post("/discover", json={"inputs": {"adapter": "linux_i2c"}}).status_code == 503
    assert client.post("/discover", json={"inputs": {}}).status_code == 503
    config = {"id": "old", "adapter": "mock"}
    assert client.post("/config", json=config).status_code == 503
    assert not state.registry.ids()
    for key in ("old", "other"):
        state.registry.set(key, {"config_id": key, "device_id": key, "config": {**config, "id": key}})
    state.registry.update_state("old", {"connected": True, "temperature_c": 23})
    assert client.get("/state?refresh=true").status_code == 503
    assert "temperature_c" not in client.get("/state").text
    from piphi_network_i2c.routes import commands
    monkeypatch.setattr(commands, "dispatch_automation_action_from_fastapi", lambda *_: pytest.fail("ledger replay"))
    assert client.post("/command", json={"command": "refresh", "device_id": "old"}).status_code == 503
    assert client.post("/deconfigure", json={}).status_code == 400
    assert client.post("/deconfigure", json={"id": "old", "config_id": "other"}).status_code == 400
    snapshot = {"container_id": "runtime-1", "configs": [config], "deleted_config_ids": ["other"]}
    assert client.post("/configs/sync", json=snapshot).status_code == 503
    assert client.post("/deconfigure/old").json()["removed"] is True
    assert client.post("/deconfigure/old").json()["removed"] is False
    assert state.registry.ids() == ["other"]
    assert client.post("/config/sync", json={**snapshot, "configs": []}).json()["removed"] == ["other"]


def test_no_implicit_adapter_or_anonymous_cleanup(monkeypatch):
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    assert TestClient(create_app()).post("/deconfigure/old").status_code == 503
    with pytest.raises(ValueError):
        sensors.normalize_config({})


@pytest.fixture
def core_cleanup(monkeypatch):
    target, scope = str(uuid4()), str(uuid4())
    monkeypatch.setenv("PIPHI_CONTAINER_ID", scope)
    headers = {"X-PiPhi-Integration-Token": "test-only", "X-Container-Id": scope}
    config = {
        "id": target, "config_id": target, "container_id": scope, "integration_id": str(uuid4()),
        "adapter": "retired", "device": {"id": "device-local"}, "secret": "not-for-response",
    }
    state.registry.set(target, {"config_id": target, "device_id": "demo", "container_id": scope})
    state.registry.update_state(target, {"connected": False})
    return TestClient(create_app(), headers=headers), config


def test_core_deconfigure_envelope_and_repeat(core_cleanup):
    client, config = core_cleanup
    for expected in (True, False):
        response = client.post("/deconfigure", json={"config": config})
        assert response.status_code == 200
        assert response.json()["config_id"] == config["id"]
        assert response.json()["removed"] is expected
        assert "not-for-response" not in response.text
    assert not state.registry.ids() and not state.registry.state_snapshots


def test_reject_ambiguous_cleanup_before_removal(core_cleanup):
    client, config = core_cleanup
    path = "/deconfigure/" + config["id"]
    wrong = str(uuid4())
    for body in (
        {"config": {"id": wrong, "config_id": wrong}}, {"config_id": wrong}, {"device_id": wrong},
        {"config": None}, {"config": []}, {"config": {}}, {"config": {"id": False}},
        {"config": {**config, "config_id": wrong}}, {"config": {**config, "configId": wrong}},
        {"config": config, "id": wrong}, {"config": config, "configId": wrong},
        {"config": config, "containerId": wrong}, {"config": {**config, "container_id": wrong}},
        {"id": " padded "}, {"id": config["id"], "config_id": None},
    ):
        assert client.post(path, json=body).status_code in (400, 403, 422)
    assert client.post(path, content="null", headers={"Content-Type": "application/json"}).status_code == 400
    assert client.post(path, content='{"id":"wrong","id":"' + config["id"] + '"}').status_code == 400
    del client.headers["X-Container-Id"]
    assert client.post(path).status_code == 403
    client.headers["X-Container-Id"] = config["container_id"]
    assert client.post(path, headers={"X-Container-Id": wrong}).status_code == 403
    assert client.post("/deconfigure", json={"config": config}, headers={"X-Container-Id": wrong}).status_code == 403
    assert client.post("/deconfigure", content="{", headers={"X-PiPhi-Integration-Token": "bad"}).status_code == 401
    assert client.post("/configs/sync", json={"configs": [], "container_id": wrong}).status_code == 403
    assert state.registry.ids() == [config["id"]]
    assert client.post(path, json={"config": config}).json()["removed"] is True
