"""Durable, owner-scoped ADB cleanup reservations (never command leases)."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path


def fingerprint(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


class CleanupUnavailable(RuntimeError):
    """No safe decision can be made for this owner and dependency."""


class AdbCleanup:
    def __init__(self, container: str, endpoint: str, token: str):
        ledger = Path(os.getenv("PIPHI_AUTOMATION_LEDGER_PATH", "./data/automation-actions.sqlite3"))
        self.path = ledger.with_name("android-tv-adb.sqlite3")
        self.installation = os.getenv("PIPHI_INTEGRATION_ID", "").strip()
        self.container = container
        self.owner = fingerprint(self.installation, container)
        self.peer = fingerprint(endpoint, token)
        self.pending: set[str] = set()
        self.retired: set[str] = set()
        self.restorable: set[str] = set()
        self._loaded = False

    def load(self) -> None:
        if (
            not self.installation
            or os.getenv("PIPHI_INTEGRATION_ID", "").strip() != self.installation
            or os.getenv("PIPHI_CONTAINER_ID", "").strip() != self.container
        ):
            raise CleanupUnavailable
        if self._loaded:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS adb_cleanup ("
                    "owner TEXT NOT NULL, config_id TEXT NOT NULL, peer TEXT NOT NULL, "
                    "phase TEXT NOT NULL, PRIMARY KEY(owner, config_id))"
                )
                db.execute("BEGIN IMMEDIATE")
                rows = db.execute(
                    "SELECT config_id, peer, phase FROM adb_cleanup WHERE owner=?", (self.owner,)
                ).fetchall()
                # Clean shutdown grants one opportunity to restore. Re-arm
                # before exposing it, even if Core hasn't sent its row yet.
                db.execute(
                    "UPDATE adb_cleanup SET phase='reserved' "
                    "WHERE owner=? AND peer=? AND phase='clean'",
                    (self.owner, self.peer),
                )
        except (OSError, sqlite3.Error):
            raise CleanupUnavailable from None
        destinations = {"reserved": self.pending, "removed": self.retired, "clean": self.restorable}
        for key, peer, phase in rows:
            if peer != self.peer or phase not in destinations or not isinstance(key, str) or not key.strip():
                raise CleanupUnavailable
            destinations[phase].add(key)
        self._loaded = True

    def record(self, config_id: str, phase: str) -> None:
        self.load()
        try:
            with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
                changed = db.execute(
                    "INSERT INTO adb_cleanup VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(owner, config_id) DO UPDATE SET phase=excluded.phase "
                    "WHERE peer=excluded.peer",
                    (self.owner, config_id, self.peer, phase),
                ).rowcount
                if changed != 1:
                    raise CleanupUnavailable
        except (OSError, sqlite3.Error):
            raise CleanupUnavailable from None
        self.restorable.discard(config_id)
        if phase == "removed":
            self.retired.add(config_id)
        else:
            self.retired.discard(config_id)
