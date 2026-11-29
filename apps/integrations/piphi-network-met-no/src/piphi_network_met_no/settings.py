from __future__ import annotations

import os

INTEGRATION_ID = "piphi-network-met-no"
INTEGRATION_NAME = "MET Norway Locationforecast"
INTEGRATION_VERSION = "0.1.1"
PROJECT_KIND = "integration"
PROJECT_PRESET = "cloud-polling-api"
PROJECT_DOMAIN = "cloud-api"
DEFAULT_PORT = 8090


def runtime_port() -> int:
    raw_port = os.getenv("PORT")
    if raw_port is None:
        return DEFAULT_PORT
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise ValueError("PORT must be an integer between 1 and 65535") from exc
    if not 1 <= port <= 65535:
        raise ValueError("PORT must be an integer between 1 and 65535")
    return port
