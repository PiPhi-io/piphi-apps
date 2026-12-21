"""One isolated ASGI process for the Tesla release lab; no Docker or server."""

import asyncio
import json
import os
import socket
import sys
from pathlib import Path

import httpx

import image_peer
from scripts import qualify_release_image as lab


def forbidden(*args, **kwargs):
    raise AssertionError("unexpected network or subprocess operation")


def windows_lab():
    """Emulate POSIX-only metadata in this temporary child, not crash durability."""
    root = Path(os.environ["PIPHI_TESLA_DATA_DIR"])
    assert root == Path.cwd()
    real_open, real_stat = os.open, Path.stat

    def open_file(path, flags, *args, **kwargs):
        if flags == os.O_RDONLY and path == root:
            return real_open(root / "directory-sync.stub", os.O_CREAT | os.O_WRONLY)
        return real_open(path, flags, *args, **kwargs)

    def private_stat(path, **kwargs):
        info = real_stat(path, **kwargs)
        if path.parent == root and path.suffix == ".json":
            return os.stat_result((info.st_mode & ~0o077, *info[1:]))
        return info

    os.open, Path.stat = open_file, private_stat

    # Windows asyncio normally creates a loopback listener for its wakeup pair.
    # Use an event for worker completions instead; ASGI needs no socket I/O.
    import selectors
    import threading

    wake = threading.Event()

    class LocalSelector(selectors.SelectSelector):
        def select(self, timeout=None):
            assert not self.get_map()
            wake.wait(timeout)
            wake.clear()
            return []

    class LocalLoop(asyncio.SelectorEventLoop):
        def _make_self_pipe(self):
            pass

        def _write_to_self(self):
            wake.set()

        def _close_self_pipe(self):
            pass

    return lambda: LocalLoop(LocalSelector())


def exercise(phase, loop):
    lab.run = forbidden
    receipts = image_peer.install()
    respond = httpx.AsyncHTTPTransport.handle_async_request
    calls = []

    async def observe(transport, request):
        calls.append((request.method, request.url.path))
        response = await respond(transport, request)
        assert response.status_code == 200
        if phase == "regressed" and request.url.path == vehicle:
            payload = response.json()
            payload["response"]["timestamp"] -= 1
            payload["response"]["state"] = "online"
            return httpx.Response(200, json=payload, request=request)
        return response

    httpx.AsyncHTTPTransport.handle_async_request = observe
    from piphi_network_tesla_ev.app import app, registry, service

    headers = dict(lab.build_runtime_auth_headers(
        container_id=lab.CONTAINER_ID, internal_token=lab.INTERNAL_TOKEN,
    ))
    api = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    vehicle = f"/api/1/vehicles/{image_peer.VIN}"
    reads = [("GET", vehicle), ("GET", vehicle + "/vehicle_data_cached")]
    reads.extend([("POST", httpx.URL(image_peer.TELEMETRY).path)] * 3)

    def request(container, path, *, method="GET", headers=None, payload=None, expected=200):
        before = len(calls)
        response = loop.run(api.request(method, path, headers=headers, json=payload))
        assert response.status_code == expected, (path, response.status_code)
        body = response.json()
        if path == "/command" and expected == 200:
            assert calls[before:] == ([] if body["replayed"] else reads), calls[before:]
            assert body["refreshOutcome"] == "cached" and body["state"]["stale"] is True
            assert body["state"]["vehicleState"] == "asleep" and body["state"]["online"] is False
        return body

    lab.request_json = request
    identity = Path("first-device.txt")
    try:
        if phase == "regressed":
            device = identity.read_text()
            prior = service.configs[lab.CONFIG_ID]["vehicles"][device]
            response = loop.run(api.post("/command", headers={
                **headers, "X-PiPhi-Idempotency-Key": "regressed-summary",
            }, json={"command": "refresh", "config_id": lab.CONFIG_ID, "device_id": device,
                     "params": {"force_live": True}}))
            assert response.status_code == 200
            result = response.json()
            assert not result["replayed"] and result["refreshOutcome"] == "last_known"
            state = result["state"]
            assert state["vehicleState"] == "asleep" and not state["online"] and state["stale"]
            assert state["sampleTimes"]["vehicleState"] == prior["sampleTimes"]["vehicleState"]
            assert calls == reads[:2] and not receipts
            return
        if phase == "configure":
            identity.write_text(lab.assert_runtime("offline", headers))
            assert calls == [("POST", "/oauth2/v3/token"), ("GET", "/api/1/vehicles"), *reads]
        elif phase == "restart":
            restored = service.configs[lab.CONFIG_ID]["vehicles"][identity.read_text()]
            assert restored["vehicleState"] == "asleep" and not restored["online"]
            lab.assert_runtime("offline", headers, restored_device=identity.read_text())
            assert calls == reads
        if phase != "removed":
            assert service.data["owner"] == {
                "integration_id": lab.INTEGRATION_ID, "container_id": lab.CONTAINER_ID,
            }
            checks = lab.validate_receipts(receipts, identity.read_text())
            Path(f"{phase}.json").write_text(json.dumps(checks))
            if phase == "configure":
                return
            calls.clear()
        lab.assert_removal("offline", headers, retry=phase == "removed")
        assert not registry.ids() and not service.configs and not service.pending_removals
        assert not service.credentials.account_refs() and not calls
    finally:
        loop.run(api.aclose())


if __name__ == "__main__":
    socket.getaddrinfo = forbidden
    socket.socket.bind = socket.socket.listen = socket.socket.connect = socket.socket.connect_ex = forbidden
    with asyncio.Runner(loop_factory=windows_lab() if os.name == "nt" else None) as runner:
        exercise(sys.argv[1], runner)
