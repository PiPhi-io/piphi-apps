"""Durable evidence, never a queue of hardware writes to replay."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .modbus_tcp import ModbusTCPClient, _tcp_endpoint
from .runtime_auth import managed_credentials
from .schemas import CoilCommandProfile, DeviceConfig
from .sidecar_client import ModbusSidecarClient

Client = ModbusTCPClient | ModbusSidecarClient


@dataclass(frozen=True)
class Attempt:
    config_id: str
    command_id: str
    attempt_id: str
    target: str
    point_ids: str
    reset_values: str

    def key(self):
        return (self.config_id, self.command_id, self.attempt_id, self.target,
                self.point_ids, self.reset_values)


def _path() -> Path:
    return Path(os.getenv("PIPHI_MODBUS_PULSE_JOURNAL_PATH", "./data/modbus-pulse-resets.sqlite3"))


def _target(config: DeviceConfig, client: Client) -> str:
    container, token = managed_credentials()
    if not container or not token or config.container_id != container or not config.writes_enabled:
        raise ValueError("pulse_target_scope_mismatch")
    if config.transport in {"ascii_sidecar", "rtu_sidecar"}:
        if not re.fullmatch(r"/dev/serial/by-id/[^/.\s][^/\s]*", config.serial_port or ""):
            raise ValueError("pulse_target_unstable_serial_port")
        endpoint = client.base_url
    else:
        host, port = _tcp_endpoint(config.host, default_port=802 if config.transport == "tls" else 502)
        # A hostname can resolve differently between two FC15 exchanges.
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            raise ValueError("pulse_target_requires_fixed_address") from None
        if address.is_unspecified or address.is_multicast or address.is_link_local:
            raise ValueError("pulse_target_ambiguous_address")
        if (client.transport, client.name, client.port) != (config.transport, host, port):
            raise ValueError("pulse_target_endpoint_mismatch")
        endpoint = (str(address), port)
    # Hash the effective fields, including serial framing, TLS, point addresses,
    # units and command definitions. Never journal credentials or raw endpoints.
    fields = config.model_dump(mode="json", include={
        "container_id", "id", "config_id", "device_id", "transport", "host",
        "serial_port", "baud_rate", "data_bits", "stop_bits", "parity",
        "tls_server_name", "tls_ca_certificate", "profile_id", "profile_version",
        "profile_provenance", "points", "composites", "coil_commands",
    })
    raw = json.dumps([endpoint, fields], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _rows(db: sqlite3.Connection, config_id: str):
    # Legacy evidence stays intact and untrusted. Do not infer a target from
    # whichever configuration happens to be mounted on the next startup.
    for table in ("pending_pulse_resets", "pulse_attempts_v2"):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            yield from db.execute(
                f"SELECT command_id, point_ids, reset_values FROM {table} WHERE config_id=?",
                (config_id,),
            )


def has_pending(config_id: str) -> bool:
    path = _path()
    if not path.exists():
        return False
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return next(_rows(db, config_id), None) is not None


def pending_pulse_resets(config_id: str) -> list[tuple[str, list[str], list[bool]]]:
    path = _path()
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return [(cmd, json.loads(points), json.loads(values)) for cmd, points, values in _rows(db, config_id)]


def begin(config_id: str, config: DeviceConfig, binding: CoilCommandProfile, client: Client) -> Attempt:
    attempt = Attempt(config_id, binding.id, uuid4().hex, _target(config, client),
                      json.dumps(binding.point_ids), json.dumps(binding.reset_values))
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS pulse_attempts_v2 (
                config_id TEXT PRIMARY KEY, command_id TEXT NOT NULL,
                attempt_id TEXT NOT NULL, target TEXT NOT NULL,
                point_ids TEXT NOT NULL, reset_values TEXT NOT NULL,
                created_at REAL NOT NULL, phase TEXT NOT NULL
            )
        """)
        if next(_rows(db, config_id), None) is not None:
            raise ValueError("unresolved_pulse")
        db.execute(
            "INSERT INTO pulse_attempts_v2 VALUES (?,?,?,?,?,?,?,'assertion_started')",
            (*attempt.key(), time.time()),
        )
    return attempt


_MATCH = "config_id=? AND command_id=? AND attempt_id=? AND target=? AND point_ids=? AND reset_values=?"


def claim_reset(attempt: Attempt, config: DeviceConfig, client: Client) -> None:
    if _target(config, client) != attempt.target:
        raise ValueError("pulse_target_changed")
    with closing(sqlite3.connect(_path())) as db, db:
        changed = db.execute(
            f"UPDATE pulse_attempts_v2 SET phase='reset_started' WHERE {_MATCH} AND phase='assertion_started'",
            attempt.key(),
        )
        if changed.rowcount != 1:
            raise ValueError("unresolved_pulse")


def complete(attempt: Attempt) -> None:
    with closing(sqlite3.connect(_path())) as db, db:
        deleted = db.execute(
            f"DELETE FROM pulse_attempts_v2 WHERE {_MATCH} AND phase='reset_started'", attempt.key()
        )
        if deleted.rowcount != 1:
            raise ValueError("unresolved_pulse")
