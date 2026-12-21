"""Piphi Network Zigbee2mqtt PiPhi sidecar runtime."""

from .settings import validate_transport

# Reject stale deployments before imports construct runtime state and ledgers.
validate_transport()
