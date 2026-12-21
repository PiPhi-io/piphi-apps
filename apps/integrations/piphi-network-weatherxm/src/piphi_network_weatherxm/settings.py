from __future__ import annotations

import os

INTEGRATION_ID = "piphi-network-weatherxm"
INTEGRATION_NAME = "PiPhi Network WeatherXM"
INTEGRATION_VERSION = "0.1.4"
PROJECT_KIND = "integration"
PROJECT_PRESET = "cloud-polling-api"
PROJECT_DOMAIN = "cloud-api"
DEFAULT_PORT = 8090
DEFAULT_WEATHERXM_BASE_URL = "https://api.weatherxm.com/api/v1"


def require_mobile_endpoint(value: object) -> None:
    if value not in (None, DEFAULT_WEATHERXM_BASE_URL, DEFAULT_WEATHERXM_BASE_URL + "/"):
        raise ValueError("base_url is fixed to the WeatherXM mobile-account API endpoint")


def runtime_port() -> int:
    raw_port = os.getenv("PORT", str(DEFAULT_PORT))
    try:
        return int(raw_port)
    except ValueError:
        return DEFAULT_PORT
