from __future__ import annotations

import os

INTEGRATION_ID = "piphi-network-octopus-energy"
INTEGRATION_NAME = "Piphi Network Octopus Energy"
INTEGRATION_VERSION = "0.2.0"
PROJECT_KIND = "integration"
PROJECT_PRESET = "cloud-polling-api"
PROJECT_DOMAIN = "cloud-api"
DEFAULT_PORT = 4212


def reject_legacy_provider() -> None:
    if "PIPHI_OCTOPUS_FAKE_API" in os.environ:
        raise RuntimeError("Unset PIPHI_OCTOPUS_FAKE_API; simulated tariffs are unsupported")


# The process-wide registry and SDK coordinator cannot be rebound in place.
CONTAINER_ID = os.getenv("PIPHI_CONTAINER_ID", "")
INSTALLED_ID = os.getenv("PIPHI_INTEGRATION_ID", "")


def scope_ready() -> bool:
    return all(
        value and value == value.strip() and value == os.getenv(name)
        for name, value in (("PIPHI_CONTAINER_ID", CONTAINER_ID), ("PIPHI_INTEGRATION_ID", INSTALLED_ID))
    )


def matches_scope(payload: dict) -> bool:
    return isinstance(payload, dict) and all(
        key not in payload or payload[key] == expected
        for key, expected in (
            ("container_id", CONTAINER_ID), ("containerId", CONTAINER_ID),
            ("integration_id", INSTALLED_ID), ("integrationId", INSTALLED_ID),
        )
    )


def config_identity(*items: dict, include_id: bool = True) -> str | None:
    keys = ("id", "config_id", "configId") if include_id else ("config_id", "configId")
    values = [item[key] for item in items for key in keys if key in item]
    if not values:
        return None
    value = values[0]
    if not isinstance(value, str) or not value or value != value.strip() or any(v != value for v in values):
        raise ValueError("invalid config identity")
    return value


def runtime_port() -> int:
    raw_port = os.getenv("PORT", str(DEFAULT_PORT))
    try:
        return int(raw_port)
    except ValueError:
        return DEFAULT_PORT
