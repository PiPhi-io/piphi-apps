"""Process-independent replay barriers, never a source of device configuration."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from piphi_runtime_kit_python import RuntimeConfigSnapshot


def _key(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@contextmanager
def _journal() -> Iterator[sqlite3.Connection]:
    # Use the existing persistent sidecar volume, not the read-only snapshot mount.
    path = Path(os.getenv("PIPHI_AUTOMATION_LEDGER_PATH", "./data/automation-actions.sqlite3"))
    try:
        with closing(sqlite3.connect(path.with_suffix(".retirement.sqlite3"), timeout=1)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS retirement "
                "(key TEXT PRIMARY KEY, generation INTEGER)"
            )
            # Empty scope denotes an explicit parent POST. Snapshot ownership
            # derives from the authenticated sidecar scope, never a POST field.
            db.execute(
                "CREATE TABLE IF NOT EXISTS bus_owner "
                "(key TEXT PRIMARY KEY, scope TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS snapshot_identity "
                "(scope TEXT PRIMARY KEY, generation INTEGER, fingerprint TEXT)"
            )
            yield db
    except (sqlite3.Error, OverflowError):
        raise RuntimeError("retirement_journal_unavailable") from None


def _identity(db: sqlite3.Connection, scope: str) -> tuple[int | None, str | None]:
    row = db.execute(
        "SELECT generation, fingerprint FROM snapshot_identity WHERE scope = ?", (scope,)
    ).fetchone()
    if row is not None:
        return row
    # A legacy high-water mark proves ordering, not equal-generation identity.
    legacy = db.execute("SELECT generation FROM retirement WHERE key = ''").fetchone()
    return (legacy[0] if legacy else None), None


def _members(db: sqlite3.Connection, scope: str) -> set[str]:
    return {row[0] for row in db.execute("SELECT key FROM bus_owner WHERE scope = ?", (scope,))}


def _advance(db: sqlite3.Connection, key: str, generation: int | None) -> None:
    db.execute(
        "INSERT INTO retirement VALUES (?, ?) ON CONFLICT(key) DO UPDATE "
        "SET generation = excluded.generation WHERE generation IS NULL OR generation < excluded.generation",
        (key, generation),
    )


def retire(config_id: str, generation: int | None) -> None:
    with _journal() as db:
        key = _key(config_id)
        owner = db.execute("SELECT scope FROM bus_owner WHERE key = ?", (key,)).fetchone()
        current, _ = _identity(db, owner[0] if owner else "")
        _advance(db, key, max((g for g in (current, generation) if g is not None), default=None))


def release(config_id: str) -> None:
    with _journal() as db:
        db.execute("DELETE FROM bus_owner WHERE key = ?", (_key(config_id),))


def check_parent(config_id: str, *, claim: bool = False) -> None:
    with _journal() as db:
        key = _key(config_id)
        owner = db.execute("SELECT scope FROM bus_owner WHERE key = ?", (key,)).fetchone()
        if owner and owner[0]:
            raise ValueError("snapshot_owned_bus")
        if claim:
            db.execute("INSERT OR IGNORE INTO bus_owner VALUES (?, '')", (key,))


@dataclass(frozen=True)
class SnapshotEvidence:
    scope: str
    generation: int | None
    keys: frozenset[str]
    fingerprint: str

    @classmethod
    def from_snapshot(cls, snapshot: RuntimeConfigSnapshot) -> SnapshotEvidence:
        # Hash validated, default-expanded settings locally. Row order and
        # caller-supplied config_hash are not evidence of configuration identity.
        rows = {}
        for config in snapshot.configs:
            key = _key(config.id)
            if key in rows or not config.id.strip() or config.id != config.id.strip() or (
                config.config_id is not None and config.config_id != config.id
            ):
                raise ValueError("ambiguous_snapshot_id")
            rows[key] = config.model_dump(mode="json", exclude={"config_id"}, exclude_none=True)
        encoded = json.dumps(rows, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return cls(_key(snapshot.container_id), snapshot.generation, frozenset(rows), _key(encoded))

    def check(self) -> tuple[int | None, bool]:
        with _journal() as db:
            current, fingerprint = _identity(db, self.scope)
            if self.generation is not None and current is not None:
                if self.generation < current:
                    return current, True
                if self.generation == current and (
                    self.fingerprint != fingerprint or self.keys != _members(db, self.scope)
                ):
                    return current, True
            for key in self.keys:
                owner = db.execute("SELECT scope FROM bus_owner WHERE key = ?", (key,)).fetchone()
                if owner and owner[0] != self.scope:
                    return current, True
                row = db.execute("SELECT generation FROM retirement WHERE key = ?", (key,)).fetchone()
                if row is not None and (
                    self.generation is None or row[0] is None
                    or any(self.generation <= g for g in (row[0], current) if g is not None)
                ):
                    return current, True
            return current, False

    def commit(self) -> None:
        with _journal() as db:
            current, fingerprint = _identity(db, self.scope)
            previous = _members(db, self.scope)
            generation = current if self.generation is None else self.generation
            # Cold start has no live controllers to diff. Retire durable
            # omissions as part of the same transaction, including Core [].
            for key in previous - self.keys:
                _advance(db, key, generation)
                db.execute("DELETE FROM bus_owner WHERE key = ?", (key,))
            for key in self.keys - previous:
                db.execute("INSERT INTO bus_owner VALUES (?, ?)", (key, self.scope))
            if self.generation is not None:
                fingerprint = self.fingerprint
                db.executemany("DELETE FROM retirement WHERE key = ?", [(key,) for key in self.keys])
            elif self.fingerprint != fingerprint:
                # Unversioned reconciliation cannot certify a numbered replay.
                fingerprint = None
            db.execute(
                "INSERT OR REPLACE INTO snapshot_identity VALUES (?, ?, ?)",
                (self.scope, generation, fingerprint),
            )
