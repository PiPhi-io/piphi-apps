"""Physical write reservations in the parent's durable automation database."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from uuid import uuid4


def _digest(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, allow_nan=False).encode()).hexdigest()


def channel(model: dict, capability: str) -> str:
    # Neither a different config alias nor a new Core key changes the radio address.
    return _digest(model["metadata"]["network_identity_hash"], model["node_id"],
                   model["endpoint"], capability)


def reserve(path: str, model: dict, capability: str, value) -> str | None:
    address = channel(model, capability)
    descriptor = model["writable_values"][capability]["identity_hash"]
    attempt = uuid4().hex
    if type(value) is float and value.is_integer():
        value = int(value)
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS zwave_unresolved (
                attempt TEXT PRIMARY KEY, address TEXT NOT NULL, descriptor TEXT NOT NULL,
                desired TEXT NOT NULL, settled INTEGER NOT NULL DEFAULT 0,
                UNIQUE(address, desired)
            )
        """)
        row = db.execute("""
            INSERT INTO zwave_unresolved(attempt, address, descriptor, desired)
            VALUES (?, ?, ?, ?) ON CONFLICT(address, desired) DO NOTHING
        """, (attempt, address, descriptor, _digest(value)))
        return attempt if row.rowcount else None


def mark_returned(path: str, attempt: str) -> None:
    # Interrupted reservations stay blocked for manual review. A refresh
    # cannot clear a submission that another worker is still processing.
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute("UPDATE zwave_unresolved SET settled=1 WHERE attempt=?", (attempt,))


def outstanding(path: str, model: dict) -> dict[str, list[str]]:
    with closing(sqlite3.connect(path, timeout=1)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='zwave_unresolved'").fetchone():
            return {}
        pending = {}
        for capability, descriptor in model["writable_values"].items():
            rows = db.execute("""
                SELECT attempt FROM zwave_unresolved WHERE address=? AND descriptor=? AND settled=1
            """, (channel(model, capability), descriptor["identity_hash"]))
            attempts = [row[0] for row in rows]
            if attempts:
                pending[capability] = attempts
        return pending


def reconcile(path: str, attempts: list[str]) -> None:
    # Only release rows captured before this refresh, never later reservations.
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.executemany("DELETE FROM zwave_unresolved WHERE attempt=? AND settled=1",
                       [(attempt,) for attempt in attempts])
