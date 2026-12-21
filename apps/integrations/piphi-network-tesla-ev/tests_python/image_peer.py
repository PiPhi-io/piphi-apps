"""Read-only lab injection: replace only outbound HTTPX transport, never the driver."""

import json
import os
import runpy
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs

import httpx

from fake_fleet import VIN, FakeFleetTransport, _jwt

SCOPES = ["openid", "offline_access", "vehicle_device_data", "vehicle_cmds"]
ACCESS = _jwt("injected-lab-subject", scopes=SCOPES)
FLEET = "https://fleet-api.prd.na.vn.cloud.tesla.com"
TOKEN = "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"
TELEMETRY = "http://127.0.0.1:31419/api/v2/integrations/telemetry"
READS = {"/api/1/vehicles", f"/api/1/vehicles/{VIN}", f"/api/1/vehicles/{VIN}/vehicle_data_cached"}


def validate_telemetry(request, peer):
    for header, env in (("X-Container-Id", "PIPHI_CONTAINER_ID"),
                        ("X-PiPhi-Integration-Token", "PIPHI_INTEGRATION_INTERNAL_TOKEN")):
        if request.headers.get_list(header) != [os.environ[env]]:
            raise AssertionError("Invalid Core telemetry authentication")
    body = json.loads(request.content)
    if (set(body) != {"device_id", "config_id", "timestamp", "metrics", "units"}
            or body["config_id"] != os.environ["LAB_CONFIG_ID"]):
        raise AssertionError("Unexpected telemetry envelope or config")
    metrics = dict(body["metrics"])
    sample = peer.clock.now()
    checks = {}
    if "online" in metrics:
        group = "summary"
        sample -= timedelta(milliseconds=10)
        checks["online"] = metrics.pop("online") is (peer.vehicle_state == "online")
        expected = {"vehicle_state": peer.vehicle_state}
        units = {}
    elif "inside_temp_c" in metrics:
        group = "climate"
        sample -= timedelta(milliseconds=125)
        expected = {"inside_temp_c": 20.5, "outside_temp_c": 16.0}
        units = {"inside_temp_c": "C", "outside_temp_c": "C"}
    else:
        group = "vehicle"
        expected = {
            "battery_level": 74, "usable_battery_level": 72, "charging_state": "Disconnected",
            "battery_range_miles": 221.5, "plugged_in": False,
            "is_locked": True, "odometer_miles": 12345.6,
        }
        units = {"battery_level": "%", "usable_battery_level": "%",
                 "battery_range_miles": "mi", "odometer_miles": "mi"}
        if (datetime.fromisoformat(metrics.pop("last_refresh_at")) != sample
                or metrics["is_locked"] is not True or metrics["plugged_in"] is not False):
            raise AssertionError("Unexpected vehicle sample")
    if metrics != expected or body["units"] != units:
        raise AssertionError("Unexpected cached Fleet measurements")
    if ({"latitude", "longitude", "speed_mph", "heading_degrees"} & body["units"].keys()
            or any(value in request.content for value in (b"33.4", b"-84.4", VIN.encode()))):
        raise AssertionError("Private Fleet data reached telemetry")
    checks["sample_time"] = datetime.fromisoformat(body["timestamp"]) == sample
    return {"device_id": body["device_id"], "group": group, "checks": checks}


def install(receipt_path: Path | None = None):
    peer = FakeFleetTransport()
    if os.environ.get("LAB_NEXT_SAMPLE") == "1":
        peer.clock.advance(60)
    receipts = []
    # Stable across separate container processes. The driver must restore its own
    # persisted credentials and VIN; the peer has no access to those files.
    peer.valid_access_token = ACCESS

    async def respond(_transport, request: httpx.Request) -> httpx.Response:
        # A successful fresh read schedules delivery to Core, even in the lab.
        if request.method == "POST" and str(request.url) == TELEMETRY:
            receipts.append(validate_telemetry(request, peer))
            if receipt_path is not None:
                receipt_path.write_text(json.dumps(receipts))
            return httpx.Response(200, json={"ok": True})
        if request.method == "POST" and str(request.url) == TOKEN:
            form = parse_qs((await request.aread()).decode())
            expected = {
                "grant_type": "authorization_code", "code": "fixture-code",
                "client_id": "fixture-client", "client_secret": "fixture-secret",
                "redirect_uri": "https://fixture.invalid/oauth/callback", "audience": FLEET,
            }
            if (
                any(form.get(key) != [value] for key, value in expected.items())
                or not form.get("code_verifier")
                or set(form.get("scope", [""])[0].split()) != set(SCOPES)
            ):
                raise AssertionError("unexpected injected OAuth exchange")
            return httpx.Response(200, json={
                "access_token": ACCESS, "refresh_token": "injected-lab-refresh",
                "expires_in": 3600, "scope": " ".join(SCOPES), "token_type": "Bearer",
            })
        if (request.method == "GET" and request.url.path in READS
                and str(request.url.copy_with(query=None)) == FLEET + request.url.path):
            response = await peer.handle_async_request(request)
            if request.url.path.endswith("/" + VIN) and response.status_code == 200:
                payload = response.json()
                payload["response"]["timestamp"] = int(peer.clock.time() * 1000) - 10
                return httpx.Response(200, json=payload, request=request)
            if request.url.path.endswith("/vehicle_data_cached") and response.status_code == 200:
                # Include unsolicited private fields even though consent is off.
                payload = response.json()
                payload["response"]["state"] = "online"  # historical, not current connectivity
                payload["response"]["climate_state"]["timestamp"] -= 125
                payload["response"]["drive_state"] = {
                    "latitude": 33.4, "longitude": -84.4, "speed": 37,
                    "heading": 123, "shift_state": "P",  # no sample date
                }
                return httpx.Response(200, json=payload, request=request)
            return response
        raise AssertionError("unexpected outbound request in injected Tesla lab")

    httpx.AsyncHTTPTransport.handle_async_request = respond
    return receipts


if __name__ == "__main__":
    install(Path("/tmp/tesla-telemetry.json"))
    runpy.run_module("piphi_network_tesla_ev.main", run_name="__main__")
