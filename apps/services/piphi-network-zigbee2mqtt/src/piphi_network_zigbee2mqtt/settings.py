from __future__ import annotations

import os

INTEGRATION_ID = "piphi.service.zigbee2mqtt-sidecar"
INTEGRATION_NAME = "Zigbee2MQTT Sidecar"
INTEGRATION_VERSION = "0.1.28"
PROJECT_KIND = "sidecar"
PROJECT_PRESET = "platform-service"
PROJECT_DOMAIN = "sidecar-service"
DEFAULT_PORT = 8720
DEFAULT_ZIGBEE2MQTT_CONTAINER = "piphi-zigbee2mqtt"
DEFAULT_ZIGBEE2MQTT_IMAGE = (
    "ghcr.io/koenkk/zigbee2mqtt"
    "@sha256:fb4a6b0f6868ad1cd6a9996479802b2420e599c3463b62bbff8c8cd9a908f43a"
)
DEFAULT_ZIGBEE2MQTT_PM2_NAME = "piphi-zigbee2mqtt"
DEFAULT_ZIGBEE2MQTT_FRONTEND_PORT = 8080
DEFAULT_ZIGBEE2MQTT_CONTAINER_DATA_PATH = "/app/data"


class InvalidTransport(RuntimeError):
    pass


def validate_transport() -> None:
    if os.getenv("PIPHI_ZIGBEE2MQTT_TRANSPORT", "").strip().casefold() == "fake":
        raise InvalidTransport("Remove unsupported PIPHI_ZIGBEE2MQTT_TRANSPORT setting")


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
