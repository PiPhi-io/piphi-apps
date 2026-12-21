"""Mounted lab only: real ThinQApiClient, synthetic SDK 1.0.14 method boundary.

No LG SDK, transport, protocol or appliance compatibility is certified here.
"""
import runpy
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import patch

from piphi_network_thinqconnect.lib.client import ThinQApiClient


def reject():
    # Persist the violation in container logs even if the adapter classifies it.
    print("THINQ_LAB blocked", flush=True)
    raise AssertionError("Unexpected ThinQ lab operation")


def guard_io(event, args):
    # The managed driver may contact its local Core endpoint. No provider I/O.
    if event == "socket.connect" and args[1] != ("127.0.0.1", 31419):
        reject()
    if event == "socket.getaddrinfo" and args[:2] != ("127.0.0.1", 31419):
        reject()
    if event in {"socket.sendto", "socket.sendmsg"}:
        reject()


class RateLimited(Exception):
    code = "1306"


class ReadOnlyPeer:
    def __init__(self, limited):
        self.limited = limited
        self.calls = []

    def __getattr__(self, name):
        # Includes both SDK control spellings and unexpected fallback methods.
        reject()

    async def async_get_device_list(self):
        if self.calls:
            reject()
        self.calls.append("list")
        return [{
            "deviceId": "lab-thinq-ac",
            "deviceInfo": {
                "deviceType": "DEVICE_AIR_CONDITIONER",
                "alias": "Lab AC",
                "modelName": "Lab DualCool",
            },
        }]

    async def async_get_device_status(self, device_id):
        if device_id != "lab-thinq-ac" or self.calls != ["list"]:
            reject()
        if self.limited:
            self.calls.append("limited")
            raise RateLimited("synthetic-private-vendor-detail")
        self.calls.append("status")
        return {
            "timestamp": datetime.now(UTC).isoformat(),
            "temperature": [{"targetTemperatureC": 22}],
            "operation": "ON", "online": True,
        }

    async def async_get_device_profile(self, device_id):
        if device_id != "lab-thinq-ac" or self.calls != ["list", "status"]:
            reject()
        self.calls.append("profile")
        return {
            "main": {"resources": ["temperature", "air_flow"]},
            "controls": [{
                "method": "set_target_temperature",
                "parameters": [{"name": "temperature", "type": "number", "min": 16, "max": 30}],
            }],
        }


@asynccontextmanager
async def sdk_session(self, *, access_token, country_code, client_id):
    if access_token not in {"synthetic-lab-only", "synthetic-lab-limited"} or country_code != "US" or not client_id:
        reject()
    peer = ReadOnlyPeer(limited=access_token == "synthetic-lab-limited")
    try:
        yield peer
    finally:
        print("THINQ_LAB " + ",".join(peer.calls), flush=True)


if __name__ == "__main__":
    sys.addaudithook(guard_io)
    with patch.object(ThinQApiClient, "_api", sdk_session):
        runpy.run_module("piphi_network_thinqconnect.app", run_name="__main__", alter_sys=True)
