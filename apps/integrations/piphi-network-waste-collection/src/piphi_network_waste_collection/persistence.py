"""Versioned SQLite persistence for manual schedules."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2


class ScheduleStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def migrate(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version == 0:
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS schedules (
                    config_id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    schema_version INTEGER NOT NULL DEFAULT 2
                    )"""
                )
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            elif version == 1:
                columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(schedules)")
                }
                if "schema_version" not in columns:
                    connection.execute(
                        "ALTER TABLE schedules ADD COLUMN schema_version INTEGER NOT NULL DEFAULT 1"
                    )
                connection.execute("UPDATE schedules SET schema_version = 2")
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            elif version != SCHEMA_VERSION:
                raise RuntimeError(f"unsupported schedule database version: {version}")

    def save(self, config_id: str, payload: dict[str, Any], updated_at: str) -> None:
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """INSERT INTO schedules(config_id, payload, updated_at, schema_version)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(config_id) DO UPDATE SET
                  payload=excluded.payload,
                  updated_at=excluded.updated_at,
                  schema_version=excluded.schema_version""",
                (config_id, encoded, updated_at, SCHEMA_VERSION),
            )

    def delete(self, config_id: str) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM schedules WHERE config_id = ?", (config_id,))

    def load_rows(self) -> list[tuple[str, str]]:
        """Keep the storage key and original JSON together until restore validates them."""
        if not self.path.exists():
            return []
        with self._connect() as connection:
            return connection.execute(
                "SELECT config_id, payload FROM schedules ORDER BY config_id"
            ).fetchall()

    def load_all(self) -> list[dict[str, Any]]:
        return [json.loads(payload) for _, payload in self.load_rows()]

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5)
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection
