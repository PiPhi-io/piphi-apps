from __future__ import annotations

import json
import os
import stat
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


def _ensure_private_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    _ensure_private_parent(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, sort_keys=True, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def _read(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return default
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise PermissionError(f"Refusing non-private state file: {path}")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"State file must contain an object: {path}")
    return value


@dataclass(frozen=True, slots=True)
class TokenSet:
    access_token: str
    refresh_token: str
    expires_at: float
    scope: tuple[str, ...]
    subject: str
    region: str

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "TokenSet":
        return cls(
            access_token=str(value["access_token"]),
            refresh_token=str(value["refresh_token"]),
            expires_at=float(value["expires_at"]),
            scope=tuple(str(item) for item in value.get("scope", [])),
            subject=str(value["subject"]),
            region=str(value["region"]),
        )


class CredentialStore:
    """Private rotating-token and VIN store; values never enter runtime responses."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _all(self) -> dict[str, Any]:
        return _read(self.path, {"schema_version": 1, "accounts": {}})

    def load(self, account_ref: str) -> tuple[TokenSet, dict[str, dict[str, Any]]] | None:
        account = self._all().get("accounts", {}).get(account_ref)
        if not isinstance(account, dict):
            return None
        return TokenSet.from_dict(account["tokens"]), dict(account.get("vehicles", {}))

    def save(
        self,
        account_ref: str,
        tokens: TokenSet,
        vehicles: dict[str, dict[str, Any]],
    ) -> None:
        value = self._all()
        accounts = value.setdefault("accounts", {})
        accounts[account_ref] = {"tokens": {**asdict(tokens), "scope": list(tokens.scope)}, "vehicles": vehicles}
        _atomic_write(self.path, value)

    def save_tokens(self, account_ref: str, tokens: TokenSet) -> None:
        value = self._all()
        account = value.get("accounts", {}).get(account_ref)
        if not isinstance(account, dict):
            raise KeyError(account_ref)
        account["tokens"] = {**asdict(tokens), "scope": list(tokens.scope)}
        _atomic_write(self.path, value)

    def remove(self, account_ref: str) -> bool:
        value = self._all()
        removed = value.get("accounts", {}).pop(account_ref, None) is not None
        if removed:
            _atomic_write(self.path, value)
        return removed


class RuntimeStore:
    """Atomic durable public state, request ledger, and action checkpoints."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, Any]:
        value = _read(
            self.path,
            {"schema_version": 1, "configs": {}, "budgets": {}, "backoff": {}},
        )
        for config in value.get("configs", {}).values():
            for vehicle in config.get("vehicles", {}).values():
                action = vehicle.get("lastAction")
                if isinstance(action, dict) and action.get("status") == "running":
                    action["status"] = "interrupted"
                    action["errorCategory"] = "runtime_restarted"
        return value

    def save(self, value: dict[str, Any]) -> None:
        _atomic_write(self.path, value)
