"""Owner/target lifecycle: pending cleanup, authorized profile, or retired.

A serial dispatch always owns a pending row first. Authorization and verified
removal consume that exact row transactionally; neither implies a hardware reset.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from . import pulse_journal
from .runtime_auth import managed_credentials
from .schemas import DeviceConfig
from .sidecar_client import SIDECAR_ORIGIN, ModbusSidecarClient


class RemovalHeld(RuntimeError):
    """No safe ownership or durable transition could be established."""


def owner_key() -> str:
    container, _ = managed_credentials()
    installed = os.getenv("PIPHI_INTEGRATION_ID", "").strip()
    # Preserve legacy container-only rows only for unprovisioned installations.
    return json.dumps([container, installed]) if installed else container


@dataclass(frozen=True)
class Fence:
    revision: str
    generation: int | None
    authorized_profile: str | None
    # Serial endpoint digest or LOCAL. Older authorization rows have no
    # transport proof and cannot by themselves prove remote absence.
    binding: str | None = None


LOCAL = "local"


def fingerprint(config: DeviceConfig) -> str:
    fields = config.model_dump(mode="json", include={
        "id", "config_id", "device_id", "transport", "host", "serial_port", "baud_rate",
        "parity", "stop_bits", "data_bits", "points", "profile_id", "profile_version",
        "coil_commands", "composites", "writes_enabled", "register_address", "unit_id",
    })
    fields["config_id"] = config.config_id or config.id
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Reservation:
    config_id: str
    owner: str
    profile: str
    attempt: str
    target: str

    def key(self):
        return (self.config_id, self.owner, self.profile, self.attempt, self.target)


def _binding(config_id, owner, profile, attempt, client):
    endpoint = getattr(client, "base_url", SIDECAR_ORIGIN).rstrip("/")
    raw = json.dumps([owner, config_id, endpoint, profile, attempt], separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _fallback() -> Path:
    path = pulse_journal._path()
    return path.with_name(path.name + ".cleanup.sqlite3")


def _read(path, table, query, params=()):
    try:
        path.stat()
    except FileNotFoundError:
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone():
            return []
        return db.execute(query, params).fetchall()


@dataclass(frozen=True)
class SnapshotDecision:
    generation: int
    fingerprint: str | None = None


def snapshot_decision(owner: str) -> SnapshotDecision | None:
    # A legacy two-column row proves ordering only, never the reviewed content.
    rows = _read(pulse_journal._path(), "snapshot_generation_v1",
                 "SELECT * FROM snapshot_generation_v1 WHERE owner=?", (owner,))
    return SnapshotDecision(*rows[0][1:]) if rows else None


def commit_snapshot(owner: str, generation: int, fingerprint: str | None) -> None:
    """A full inventory also decides absence for IDs never seen locally."""
    if owner != owner_key():
        raise RemovalHeld()
    path = pulse_journal._path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS snapshot_generation_v1 (
                owner TEXT PRIMARY KEY, generation INTEGER NOT NULL, fingerprint TEXT
            )
        """)
        if "fingerprint" not in {col[1] for col in db.execute("PRAGMA table_info(snapshot_generation_v1)")}:
            db.execute("ALTER TABLE snapshot_generation_v1 ADD COLUMN fingerprint TEXT")
        changed = db.execute("""
            INSERT INTO snapshot_generation_v1(owner, generation, fingerprint) VALUES (?, ?, ?)
            ON CONFLICT(owner) DO UPDATE SET generation=excluded.generation, fingerprint=excluded.fingerprint
            WHERE generation < excluded.generation
        """, (owner, generation, fingerprint))
        if changed.rowcount != 1:
            raise RemovalHeld()


def _pending(path: Path) -> dict[str, Reservation]:
    return {row[0]: Reservation(*row) for row in _read(
        path, "serial_removals_v1",
        "SELECT config_id, owner, profile, attempt, target FROM serial_removals_v1",
    )}


def pending() -> dict[str, Reservation]:
    rows = _pending(pulse_journal._path())
    for key, row in _pending(_fallback()).items():
        if rows.setdefault(key, row) != row:
            raise RemovalHeld()
    return rows


def fences(path: Path | None = None) -> dict[str, Fence]:
    # The binding column is appended on the first journal transition.
    return {row[1]: Fence(*row[2:]) for row in _read(
        path or pulse_journal._path(), "serial_fences_v1",
        "SELECT * FROM serial_fences_v1 WHERE owner=?",
        (owner_key(),),
    )}


def _schema(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS serial_fences_v1 (
            owner TEXT NOT NULL, config_id TEXT NOT NULL, revision TEXT NOT NULL,
            generation INTEGER, authorized_profile TEXT, binding TEXT, PRIMARY KEY(owner, config_id)
        )
    """)
    if "binding" not in {col[1] for col in db.execute("PRAGMA table_info(serial_fences_v1)")}:
        db.execute("ALTER TABLE serial_fences_v1 ADD COLUMN binding TEXT")


def _retire(db, row: Reservation, generation: int | None):
    _schema(db)
    db.execute("""
        INSERT INTO serial_fences_v1 VALUES (?,?,?,?,NULL,NULL)
        ON CONFLICT(owner, config_id) DO UPDATE SET
            revision=excluded.revision, authorized_profile=NULL, binding=NULL,
            generation=CASE WHEN generation IS NULL OR excluded.generation > generation
                            THEN excluded.generation ELSE generation END
    """, (row.owner, row.config_id, row.attempt, generation))


def advance_omissions(owner: str, omitted: dict[str, Fence], generation: int) -> None:
    """Commit negative decisions even if no local device remained to remove."""
    if owner != owner_key():
        raise RemovalHeld()
    with closing(sqlite3.connect(pulse_journal._path())) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for key, fence in omitted.items():
            changed = db.execute("""
                UPDATE serial_fences_v1 SET generation=?, revision=?
                WHERE owner=? AND config_id=? AND revision=? AND authorized_profile IS NULL
                  AND (generation IS NULL OR generation < ?)
            """, (generation, uuid4().hex, owner, key, fence.revision, generation))
            if changed.rowcount != 1:
                raise RemovalHeld()


def _consume(db, row: Reservation):
    deleted = db.execute(
        "DELETE FROM serial_removals_v1 WHERE config_id=? AND owner=? AND profile=? "
        "AND attempt=? AND target=?", row.key(),
    )
    if deleted.rowcount != 1:
        raise RemovalHeld()


def authorize(config_id: str, config: DeviceConfig, previous: Fence | Reservation, generation: int | None):
    profile = fingerprint(config)
    with closing(sqlite3.connect(pulse_journal._path())) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _schema(db)
        if isinstance(previous, Reservation):
            if previous.profile != profile or previous.owner != owner_key() or previous.config_id != config_id:
                raise RemovalHeld()
            _consume(db, previous)
            expected = revision = previous.attempt
            binding = previous.target
        else:
            expected, revision, binding = previous.revision, uuid4().hex, LOCAL
        updated = db.execute("""
            UPDATE serial_fences_v1 SET revision=?, authorized_profile=?, binding=?,
                generation=CASE WHEN generation IS NULL OR ? > generation THEN ? ELSE generation END
            WHERE owner=? AND config_id=? AND revision=?
        """, (revision, profile, binding, generation, generation, owner_key(), config_id, expected))
        if updated.rowcount != 1:
            raise RemovalHeld()


def retire_local(config_id: str, fence: Fence, generation: int | None) -> None:
    with closing(sqlite3.connect(pulse_journal._path())) as db, db:
        changed = db.execute("""
            UPDATE serial_fences_v1 SET revision=?, authorized_profile=NULL, binding=NULL,
                generation=CASE WHEN generation IS NULL OR ? > generation THEN ? ELSE generation END
            WHERE owner=? AND config_id=? AND revision=? AND binding=?
        """, (uuid4().hex, generation, generation, owner_key(), config_id, fence.revision, LOCAL))
        if changed.rowcount != 1:
            raise RemovalHeld()


def validate(row: Reservation, client: ModbusSidecarClient) -> None:
    container, token = managed_credentials()
    owner = owner_key()
    if not container or not token or owner != row.owner or row.target != _binding(
        row.config_id, owner, row.profile, row.attempt, client
    ):
        raise RemovalHeld()


def begin_activation(config_id: str, config: DeviceConfig, client: ModbusSidecarClient,
                     generation: int | None) -> Reservation:
    owner = owner_key()
    if config.container_id != managed_credentials()[0] or config_id in _pending(_fallback()):
        raise RemovalHeld()
    profile = fingerprint(config)
    attempt = uuid4().hex
    row = Reservation(config_id, owner, profile, attempt, _binding(config_id, owner, profile, attempt, client))
    validate(row, client)
    _insert(pulse_journal._path(), row, generation)
    return row


def begin_cleanup(config_id: str, fence: Fence, client: ModbusSidecarClient,
                  generation: int | None) -> Reservation:
    if not fence.authorized_profile or not fence.binding or fence.binding == LOCAL:
        raise RemovalHeld()
    # Even with a live client, use the original authorized binding. Mutating
    # a cached endpoint must never redirect an outstanding cleanup.
    owner = owner_key()
    profile = fence.authorized_profile
    validate(Reservation(config_id, owner, profile, fence.revision, fence.binding), client)
    attempt = uuid4().hex
    row = Reservation(config_id, owner, profile, attempt, _binding(config_id, owner, profile, attempt, client))
    try:
        _insert(pulse_journal._path(), row, generation)
    except (sqlite3.Error, OSError):
        # No dispatch on an unsuccessful primary commit. A separate file can
        # still protect restart if just the primary DB/table is unwritable.
        if not pulse_journal._path().is_dir():
            _insert(_fallback(), row, generation)
        raise
    return row


def _insert(path: Path, row: Reservation, generation: int | None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS serial_removals_v1 (
                config_id TEXT PRIMARY KEY, owner TEXT NOT NULL, profile TEXT NOT NULL,
                attempt TEXT NOT NULL, target TEXT NOT NULL
            )
        """)
        db.execute("INSERT INTO serial_removals_v1 VALUES (?,?,?,?,?)", row.key())
        _retire(db, row, generation)


def promote(row: Reservation, client: ModbusSidecarClient, generation: int | None):
    validate(row, client)
    if _pending(_fallback()).get(row.config_id) != row:
        return
    primary = _pending(pulse_journal._path()).get(row.config_id)
    if primary is None:
        original = fences(_fallback())[row.config_id].generation
        _insert(pulse_journal._path(), row, original if original is not None else generation)
    elif primary != row:
        raise RemovalHeld()
    # A crash between commits leaves two identical reservations, never zero.
    with closing(sqlite3.connect(_fallback())) as db, db:
        db.execute("DELETE FROM serial_removals_v1 WHERE config_id=? AND attempt=?", (row.config_id, row.attempt))


def complete(row: Reservation, client: ModbusSidecarClient, generation: int | None) -> None:
    validate(row, client)
    with closing(sqlite3.connect(pulse_journal._path())) as db, db:
        _consume(db, row)
        _retire(db, row, generation)
