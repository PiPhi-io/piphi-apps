from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, TypedDict

MAX_RECEIPTS = 256
_MARKER = b"wled-state-v1\n"
_PREPARED = re.compile(rb"wled-prepare-v1:(absent|[a-f0-9]{64}):([a-f0-9]{64})")
_HEX = re.compile("[a-f0-9]{64}")
type Records = dict[str, dict[str, Any]]


class CatalogReceipt(TypedDict):
    resolved_id: int
    recovered: bool


type Receipts = dict[str, tuple[str, bool | CatalogReceipt | None]]

# All lifecycle and command transactions run in submission order. Cancelling
# the waiter cannot let a later save overtake a still-running file replacement.
_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wled-state")
# Last observed result, never authorization to skip a check. Only the writer
# publishes changes, including work that outlives a cancelled HTTP request.
storage_ready: bool | None = None
# Process-local evidence, independent of active devices and probe results.
# Key by configured location, not inode: replacing a mount must not reset it.
_known_snapshots: set[Path] = set()


class StorageUnavailable(OSError):
    """Safe to expose through configuration sync without disclosing paths."""


def _run[T](operation: Callable[..., T], *args: Any) -> T:
    global storage_ready
    try:
        return operation(*args)
    except (OSError, TypeError, ValueError, RecursionError):
        storage_ready = False
        raise StorageUnavailable("storage_unavailable") from None


async def transaction[T](operation: Callable[..., T], *args: Any) -> T:
    return await asyncio.get_running_loop().run_in_executor(_writer, _run, operation, *args)


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _encode(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _path() -> Path:
    return Path(os.getenv("PIPHI_STATE_SNAPSHOT_PATH", "/var/lib/piphi/wled-state.json")).absolute()


def _marker(path: Path) -> Path:
    return path.with_name(path.name + ".initialized")


def _validate(rows: Any) -> Receipts:
    if not isinstance(rows, list) or len(rows) > MAX_RECEIPTS:
        raise ValueError("Invalid WLED receipts")
    result: Receipts = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 3:
            raise ValueError("Invalid WLED receipt")
        key, signature, outcome = row
        if not all(isinstance(x, str) and _HEX.fullmatch(x) for x in (key, signature)) or key in result:
            raise ValueError("Invalid WLED receipt")
        if outcome is not None and type(outcome) is not bool and (
            not isinstance(outcome, dict) or set(outcome) != {"resolved_id", "recovered"}
            or type(outcome["recovered"]) is not bool or type(outcome["resolved_id"]) is not int
            or not 0 <= outcome["resolved_id"] <= 65535
        ):
            raise ValueError("Invalid WLED catalog receipt")
        if isinstance(outcome, dict):
            result[key] = (signature, CatalogReceipt(
                resolved_id=outcome["resolved_id"], recovered=outcome["recovered"]
            ))
        else:
            result[key] = (signature, outcome)
    return result


def _optional(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _digest(content: bytes | None) -> bytes:
    return b"absent" if content is None else hashlib.sha256(content).hexdigest().encode()


def load_state(*, repair: bool = True) -> Records:
    path = _path()
    marker = _optional(_marker(path))
    content = _optional(path)
    # During first initialization only, either side of the atomic rename
    # can be present. Never infer a new installation from a damaged pair.
    prepared = _PREPARED.fullmatch(marker or b"")
    if prepared:
        digest = _digest(content)
        if digest == prepared[2]:
            marker = _MARKER
        elif digest == prepared[1]:
            marker = None
        else:
            raise ValueError("Interrupted WLED initialization does not match storage")
    if content is None:
        if marker is None and path not in _known_snapshots:
            return {}
        raise ValueError("Missing initialized WLED state")
    raw = content.decode("utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise TypeError("invalid persisted state")
    if marker is not None:
        if (marker != _MARKER or set(data) != {"version", "records", "checksum"}
                or type(data["version"]) is not int or data["version"] != 1
                or not isinstance(data["records"], dict) or raw != _encode(data)
                or fingerprint(_encode(data["records"])) != data["checksum"]):
            raise ValueError("Invalid WLED snapshot")
        data = data["records"]
    for record in data.values():
        if (not isinstance(record, dict) or not isinstance(record.get("owner"), dict)
                or set(record["owner"]) != {"container_id", "integration_id"}
                or not all(x is None or isinstance(x, str) for x in record["owner"].values())
                or not isinstance(record.get("mac"), str) or not re.fullmatch("[a-f0-9]{12}", record["mac"])
                or record.get("device_id") != "wled-" + record["mac"]):
            raise ValueError("Invalid WLED snapshot identity")
        if marker is None:
            if "receipts" in record:
                raise ValueError("Missing WLED initialization marker")
            record["receipts"] = []  # Legacy identity-only snapshot.
        _validate(record.get("receipts"))
    _known_snapshots.add(path)
    if repair and prepared and marker == _MARKER:
        _replace(_marker(path), _MARKER)
    return data


def check_standalone_storage() -> None:
    # Validate and probe in a single writer turn, without finishing a migration.
    load_state(repair=False)
    probe_storage()


def _sync_directory(parent: Path) -> None:
    if os.name == "posix":
        directory = os.open(parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def probe_storage() -> None:
    global storage_ready
    parent = _path().parent
    probe = parent / f".wled-probe-{secrets.token_hex(16)}"
    fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        try:
            if os.write(fd, b"1") != 1:
                raise OSError("short storage probe write")
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        probe.unlink()
    _sync_directory(parent)
    storage_ready = True


def _replace(path: Path, content: bytes) -> None:
    # One writer, one staging name. Retire any interrupted staging file
    # before the next commit (including explicit deconfiguration).
    temporary = path.with_name(path.name + ".tmp")
    temporary.unlink(missing_ok=True)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        _sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _commit(records: Records) -> None:
    global storage_ready
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = _encode({"version": 1, "records": records, "checksum": fingerprint(_encode(records))}).encode()
    initializing = _optional(_marker(path)) != _MARKER
    if initializing:
        previous = _optional(path)
        if previous is None and path in _known_snapshots:
            raise ValueError("Missing initialized WLED state")
        before = _digest(previous)
        _replace(_marker(path), b"wled-prepare-v1:" + before + b":" + _digest(payload))
    _replace(path, payload)
    _known_snapshots.add(path)
    if initializing:
        _replace(_marker(path), _MARKER)
    storage_ready = True


def save_state(data: Records) -> Records:
    # A lifecycle snapshot can have been assembled before a sibling's POST.
    # Never take command history from the caller's cached copy.
    disk = load_state()
    records = {}
    for key, record in data.items():
        prior = disk.get(key, {})
        same_owner = prior.get("owner") == record["owner"]
        if same_owner and prior["mac"] != record["mac"]:
            raise ValueError("WLED snapshot hardware changed")
        records[key] = {**record, "receipts": prior["receipts"] if same_owner else []}
    _commit(records)
    return records


def rollback_candidate(config_id: str, previous: dict[str, Any] | None, staged: dict[str, Any]) -> None:
    """Queued behind a cancelled save, while its configuration is still locked."""
    records = load_state()
    current = records.get(config_id)
    if current == previous:
        return
    prior = previous if previous and previous["owner"] == staged["owner"] else None
    expected = {**staged, "receipts": prior["receipts"] if prior else []}
    if current != expected:
        raise ValueError("WLED candidate history changed during rollback")
    if previous is None:
        del records[config_id]
    else:
        records[config_id] = previous
    # Re-read siblings above: their reservations can advance independently.
    _commit(records)


def read_receipts(config_id: str, owner: dict[str, Any], mac: str) -> Receipts:
    record = load_state().get(config_id)
    if not record or record["owner"] != owner or record["mac"] != mac:
        raise ValueError("WLED receipt scope changed")
    return _validate(record["receipts"])


def update_receipts(config_id: str, owner: dict[str, Any], mac: str,
                    expected: Receipts, replacement: Receipts) -> None:
    records = load_state()
    record = records.get(config_id)
    if (not record or record["owner"] != owner or record["mac"] != mac
            or _validate(record["receipts"]) != expected):
        raise ValueError("WLED receipt history changed")
    record["receipts"] = [[key, *value] for key, value in replacement.items()]
    _validate(record["receipts"])
    _commit(records)
