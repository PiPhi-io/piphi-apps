import asyncio
import runpy
import socket
import sys

import pytest
from fastapi.testclient import TestClient

import release_provider_peer as peer
from piphi_network_thinqconnect.app import app
from piphi_network_thinqconnect.contract.config import routes
from piphi_network_thinqconnect.contract.discovery import discovery
from piphi_network_thinqconnect.lib.client import ThinQApiClient, ThinQClientError
from piphi_network_thinqconnect.lib.store import credential_store, registry
from scripts import qualify_release_image as lab


def test_release_peer_exercises_production_adapter(monkeypatch, capsys):
    original = (routes.thinq_client, discovery.thinq_client)
    original_session = ThinQApiClient._api
    hooks = []
    monkeypatch.setenv("PIPHI_CONTAINER_ID", lab.CONTAINER_ID)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", lab.INTERNAL_TOKEN)
    monkeypatch.setattr(routes, "schedule_telemetry_delivery", lambda **kwargs: None)
    monkeypatch.setattr(routes, "schedule_event_send", lambda **kwargs: None)
    monkeypatch.setattr(socket.socket, "connect", lambda *args: pytest.fail("unexpected socket connection"))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args: pytest.fail("unexpected DNS lookup"))
    headers = dict(lab.build_runtime_auth_headers(container_id=lab.CONTAINER_ID, internal_token=lab.INTERNAL_TOKEN))

    def exercise(module, *, run_name, alter_sys):
        assert module == "piphi_network_thinqconnect.app" and run_name == "__main__" and alter_sys
        assert len(hooks) == 1
        assert (routes.thinq_client, discovery.thinq_client) == original
        assert all(type(client) is ThinQApiClient for client in original)
        with TestClient(app) as client:
            def request(container, path, *, method="GET", headers=None, payload=None, expected=200):
                response = client.request(method, path, headers=headers, json=payload)
                assert response.status_code == expected, response.text
                return response.json()

            monkeypatch.setattr(lab, "request", request)
            lab.assert_auth("asgi")
            lab.assert_legacy_rejected("asgi", headers)
            assert lab.assert_runtime("asgi", headers).startswith("thinq-account-")

    monkeypatch.setattr(runpy, "run_module", exercise)
    # An audit hook cannot be uninstalled from the shared pytest interpreter.
    monkeypatch.setattr(sys, "addaudithook", hooks.append)
    # Run only the external launcher's injection, never Uvicorn or a listener.
    try:
        runpy.run_path(str(lab.PEER), run_name="__main__")
        assert ThinQApiClient._api is original_session
        lab.check_peer_trace(capsys.readouterr().out)
    finally:
        registry.entries.clear()
        registry.state_snapshots.clear()
        registry.recent_events.clear()
        credential_store.clear()


@pytest.mark.parametrize("event,args", [
    ("socket.connect", (None, ("192.0.2.1", 443))),
    ("socket.getaddrinfo", ("unexpected.invalid", 443)),
    ("socket.sendto", (None, ("127.0.0.1", 31419))),
])
def test_network_guard_fails_qualification_without_opening_a_socket(event, args, capsys):
    with pytest.raises(AssertionError, match="Unexpected ThinQ"):
        peer.guard_io(event, args)
    clean = "THINQ_LAB list\nTHINQ_LAB list,limited\n" + "THINQ_LAB list,status,profile\n" * 2
    lab.check_peer_trace(clean)
    with pytest.raises(AssertionError, match="unexpected adapter"):
        lab.check_peer_trace(clean + capsys.readouterr().out)


def test_synthetic_session_blocks_unknown_device_and_writes(monkeypatch, capsys):
    monkeypatch.setattr(ThinQApiClient, "_api", peer.sdk_session)
    adapter = ThinQApiClient()
    args = {key: lab.LAB_CONFIG[key] for key in ("access_token", "country_code", "device_id", "device_type")}
    with pytest.raises(ThinQClientError) as error:
        asyncio.run(adapter.fetch_device_snapshot(**{**args, "device_id": "not-enrolled"}))
    assert error.value.category == "unsupported_device"
    assert capsys.readouterr().out.splitlines() == ["THINQ_LAB list"]
    with pytest.raises(AssertionError, match="Unexpected ThinQ"):
        asyncio.run(adapter.execute_device_command(
            **args, control_method="set_target_temperature",
            control_params={"temperature": 25}, control_resource="temperature",
        ))
    assert "THINQ_LAB blocked" in capsys.readouterr().out


def test_only_second_launch_mounts_the_sdk_peer(monkeypatch):
    commands = []
    monkeypatch.setattr(lab, "run", lambda *args: commands.append(args))
    lab.start("local-image", "untouched")
    lab.start("local-image", "injected", peer=lab.PEER, volume="isolated")
    untouched, injected = commands
    for command in commands:
        assert "--pull=never" in command
        assert command[command.index("--network") + 1] == "none"
    assert untouched[-1] == "local-image" and "--mount" not in untouched
    assert injected[-3:] == ("local-image", "python", lab.PEER_TARGET)
    assert injected[injected.index("--mount") + 1].endswith(f"dst={lab.PEER_TARGET},readonly")
