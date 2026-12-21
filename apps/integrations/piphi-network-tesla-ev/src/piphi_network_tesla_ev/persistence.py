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
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        return default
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

    def account_refs(self) -> set[str]:
        return set(self._all()["accounts"])

    def validate_restore(self, runtime: dict[str, Any]) -> None:
        """Refuse legacy lab and unpaired snapshots before publishing or rewriting state."""
        private = self._all()
        error = "Tesla volume quarantined: incompatible saved state; use a clean volume"
        if private.get("schema_version") != 1 or runtime.get("schema_version") != 1:
            raise RuntimeError(error)
        accounts = private.get("accounts")
        configs = runtime.get("configs")
        if not isinstance(accounts, dict) or not isinstance(configs, dict):
            raise RuntimeError(error)
        pending = runtime.get("pending_removals", {})
        if not isinstance(pending, dict) or any(
            not key or key in configs or not isinstance(ref, str) or not ref.startswith("tesla-account-")
            for key, ref in pending.items()
        ):
            raise RuntimeError(error)
        if len(set(pending.values())) != len(pending) or ((configs or pending) and "owner" not in runtime):
            raise RuntimeError(error)
        # Historical lab volumes shared the production schema. Check even orphaned
        # credentials, independently of the installation's current identity salt.
        for account in accounts.values():
            tokens = account.get("tokens") if isinstance(account, dict) else None
            if (
                not isinstance(tokens, dict)
                or tokens.get("subject") == "fixture-account-subject"
                or str(tokens.get("refresh_token", "")).startswith("fixture-refresh-")
            ):
                raise RuntimeError(error)
        claimed = set(pending.values())
        for config in configs.values():
            ref = config.get("account_ref")
            if ref in claimed:
                raise RuntimeError(error)
            claimed.add(ref)
            account = accounts.get(ref)
            if not account or set(config["vehicles"]) != set(account.get("vehicles", {})):
                raise RuntimeError(error)
        # With no proven mapping there is no safe target for an authenticated
        # retry. Leave both files untouched, including an absent runtime file.
        if accounts and not claimed:
            raise RuntimeError(error)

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
        self.barrier = path.with_suffix(".removals.json")

    def save_barrier(self, owner: dict[str, str], pending: dict[str, str]) -> None:
        """Fallback when the primary runtime file cannot commit removal intent."""
        _atomic_write(self.barrier, {"owner": owner, "pending_removals": pending})

    def load_barrier(self, runtime: dict[str, Any]) -> dict[str, str]:
        absent: dict[str, Any] = {}
        marker = _read(self.barrier, absent)
        if marker is absent:
            return {}
        pending = marker.get("pending_removals")
        error = "Tesla volume quarantined: invalid removal record"
        if not isinstance(pending, dict) or not pending or marker.get("owner") != runtime.get("owner"):
            raise RuntimeError(error)
        for key, ref in pending.items():
            active = runtime["configs"].get(key)
            claim = active["account_ref"] if active else runtime.get("pending_removals", {}).get(key)
            if not claim or claim != ref:
                raise RuntimeError(error)
        return pending

    def clear_barrier(self) -> None:
        try:
            self.barrier.unlink()
        except FileNotFoundError:
            return
        directory = os.open(self.barrier.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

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
