from __future__ import annotations

import os

INTEGRATION_ID = "piphi-network-waste-collection"
INTEGRATION_NAME = "PiPhi Network Waste Collection"
INTEGRATION_VERSION = "0.2.0"
PROJECT_KIND = "integration"
PROJECT_PRESET = "sensor-device"
PROJECT_DOMAIN = "local-data"
DEFAULT_PORT = 4205


def runtime_port() -> int:
    raw_port = os.getenv("PORT", str(DEFAULT_PORT))
    try:
        return int(raw_port)
    except ValueError:
        return DEFAULT_PORT
