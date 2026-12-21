from __future__ import annotations

from fastapi import APIRouter
from piphi_runtime_kit_python import (
    IntegrationDiscoveryRequest,
    build_discovery_response,
    normalize_discovery_inputs,
)

from ..contract import CONFIG_SCHEMA
from ..settings import DEFAULT_MQTT_BASE_TOPIC
from ..sidecar_client import SidecarUnavailable, Zigbee2MqttSidecarClient, device_sidecar_url
from ..zigbee_devices import inventory_current, is_import_eligible, normalize_zigbee2mqtt_device

router = APIRouter(tags=["discovery"])


@router.post("/discover")
async def discover(payload: IntegrationDiscoveryRequest | None = None):
    inputs = normalize_discovery_inputs(payload.inputs if payload else None)
    sidecar_base_url = device_sidecar_url(inputs.get("sidecar_base_url"))
    devices = _devices_from_inputs(inputs, sidecar_base_url=sidecar_base_url)
    if devices is None:
        client = Zigbee2MqttSidecarClient(sidecar_base_url)
        try:
            devices = await client.devices()
        except SidecarUnavailable:
            devices = []
    return build_discovery_response(devices)


@router.get("/ui-config")
async def ui_config():
    return CONFIG_SCHEMA


def _devices_from_inputs(inputs: dict, *, sidecar_base_url: str) -> list[dict] | None:
    if not inventory_current(inputs):
        return []
    if "devices" in inputs:
        raw_devices = inputs["devices"] if isinstance(inputs["devices"], list) else []
    elif "device" in inputs:
        raw_devices = [inputs["device"]]
    elif inputs.keys() & {"friendly_name", "friendlyName", "name", "ieee_address", "ieeeAddress"}:
        raw_devices = [inputs]
    else:
        return None
    return [
        normalize_zigbee2mqtt_device(
            device,
            default_base_topic=str(inputs.get("mqtt_base_topic") or DEFAULT_MQTT_BASE_TOPIC),
            sidecar_base_url=sidecar_base_url,
        )
        for device in raw_devices
        if isinstance(device, dict) and is_import_eligible(device)
    ]
