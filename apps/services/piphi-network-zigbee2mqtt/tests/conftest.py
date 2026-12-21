from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest


def _blocked(*args, **kwargs):
    pytest.fail("External network, coordinator or supervisor access in offline tests")


# Collection imports main.app and constructs stateful runtime singletons.
_guard = pytest.MonkeyPatch()
for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex"):
    _guard.setattr(socket, name, _blocked)
_connect = socket.socket.connect


def _offline_connect(sock, address):
    # Windows asyncio builds its private wakeup pipe with stdlib socketpair.
    if sys.platform == "win32" and sys._getframe(1).f_code is socket.socketpair.__code__:
        return _connect(sock, address)
    _blocked()


_guard.setattr(socket.socket, "connect", _offline_connect)
_guard.setattr(asyncio, "open_connection", _blocked)
for name in ("connect_ex", "sendto"):
    _guard.setattr(socket.socket, name, _blocked)
_guard.setattr(subprocess, "Popen", _blocked)
_guard.setitem(sys.modules, "paho.mqtt.client", None)

import serial
from serial.tools import list_ports

_guard.setattr(serial.Serial, "open", _blocked)
_guard.setattr(serial, "serial_for_url", _blocked)
_guard.setattr(list_ports, "comports", _blocked)
_scratch = tempfile.TemporaryDirectory(prefix="z2m-tests-")
for name in tuple(os.environ):
    if name.startswith(("PIPHI_", "MQTT_")) or name == "ENVIRONMENT":
        _guard.delenv(name)
for name, filename in {
    "PIPHI_AUTOMATION_LEDGER_PATH": "actions.sqlite3",
    "PIPHI_COORDINATOR_EVIDENCE_LEDGER_PATH": "evidence.sqlite3",
    "PIPHI_PERMIT_JOIN_STATE_PATH": "permit.json",
    "PIPHI_ZIGBEE2MQTT_CLAIM_DIR": "claims",
}.items():
    _guard.setenv(name, str(Path(_scratch.name) / filename))


def pytest_unconfigure():
    _guard.undo()
    _scratch.cleanup()


@pytest.fixture
def provider_headers(monkeypatch):
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "offline-provider")
    return {"Authorization": "Bearer offline-provider"}
