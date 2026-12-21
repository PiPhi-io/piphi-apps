from __future__ import annotations

import asyncio
import hashlib
import os
import time
from collections import defaultdict
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any, Protocol

from .oauth import OAuthError, OAuthSettings, TeslaOAuthClient
from .persistence import CredentialStore, RuntimeStore, TokenSet
from .tesla import (
    TeslaAPIError,
    TeslaClient,
    current_online,
    normalize_summary_state,
    normalize_vehicle_data_state,
)


class Clock(Protocol):
    def now(self) -> datetime: ...
    def time(self) -> float: ...
    def monotonic(self) -> float: ...
    async def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def time(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class RequestBudgetExceeded(RuntimeError):
    pass


class RemovalNotRecorded(OSError):
    """Neither durable removal record could be confirmed."""


def _runtime_owner() -> dict[str, str]:
    return {
        "container_id": os.getenv("PIPHI_CONTAINER_ID", "").strip(),
        "integration_id": os.getenv("PIPHI_INTEGRATION_ID", "").strip(),
    }


def opaque_id(kind: str, *parts: str) -> str:
    salt = os.getenv("PIPHI_IDENTITY_SALT", "piphi-network-tesla-ev")
    digest = hashlib.sha256(
        ":".join((salt, kind, *parts)).encode(errors="surrogatepass")
    ).hexdigest()[:24]
    return f"tesla-{kind}-{digest}"


def _timestamp(clock: Clock) -> str:
    return clock.now().isoformat().replace("+00:00", "Z")


def _bounded_int(value: Any, *, name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(default if value is None else value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if not minimum <= parsed <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return parsed


def normalize_options(payload: dict[str, Any]) -> dict[str, Any]:
    region = str(payload.get("region") or "na").strip().lower()
    if region not in {"na", "eu", "cn"}:
        raise ValueError("Unsupported Tesla Fleet API region")
    return {
        "region": region,
        "include_location": payload.get("include_location") is True,
        "read_only": payload.get("read_only") is not False,
        "enable_wake": payload.get("enable_wake") is True,
        "request_budget_per_day": _bounded_int(payload.get("request_budget_per_day"), name="request_budget_per_day", default=100, minimum=1, maximum=1000),
        "cached_data_budget_per_day": _bounded_int(payload.get("cached_data_budget_per_day"), name="cached_data_budget_per_day", default=48, minimum=1, maximum=500),
        "live_data_budget_per_day": _bounded_int(payload.get("live_data_budget_per_day"), name="live_data_budget_per_day", default=12, minimum=0, maximum=60),
        "wake_budget_per_day": _bounded_int(payload.get("wake_budget_per_day"), name="wake_budget_per_day", default=2, minimum=0, maximum=3),
        "wake_cooldown_minutes": _bounded_int(payload.get("wake_cooldown_minutes"), name="wake_cooldown_minutes", default=60, minimum=10, maximum=1440),
    }


class TeslaService:
    def __init__(
        self,
        *,
        credentials: CredentialStore,
        runtime_store: RuntimeStore,
        client_factory: Callable[[str, str], TeslaClient],
        oauth_factory: Callable[[OAuthSettings], TeslaOAuthClient],
        clock: Clock | None = None,
    ) -> None:
        self.credentials = credentials
        self.runtime_store = runtime_store
        self.client_factory = client_factory
        self.oauth_factory = oauth_factory
        self.clock = clock or SystemClock()
        self.data = runtime_store.load()
        credentials.validate_restore(self.data)
        if not self.owner_matches():
            raise RuntimeError("Tesla volume quarantined: runtime owner mismatch")
        barrier = runtime_store.load_barrier(self.data)
        for config_id, account in barrier.items():
            self._stage_removal(config_id, account)
        self.locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        if not barrier:
            self._persist()

    @property
    def configs(self) -> dict[str, dict[str, Any]]:
        return self.data.setdefault("configs", {})

    @property
    def pending_removals(self) -> dict[str, str]:
        return self.data.get("pending_removals", {})

    def owner_matches(self) -> bool:
        return "owner" not in self.data or self.data["owner"] == _runtime_owner()

    def unclaimed_accounts(self) -> set[str]:
        active = {row["account_ref"] for row in self.configs.values()}
        return self.credentials.account_refs().difference(active, self.pending_removals.values())

    def _check_config_target(self, config_id: str, account_ref: str) -> None:
        if not self.owner_matches():
            raise ValueError("Tesla runtime owner mismatch")
        if config_id in self.pending_removals or account_ref in self.pending_removals.values():
            raise ValueError("Tesla account removal is pending")
        if account_ref in self.unclaimed_accounts():
            raise ValueError("Tesla credentials are unclaimed")
        current = self.configs.get(config_id)
        if current and current["account_ref"] != account_ref:
            raise ValueError("Tesla account mismatch")

    def _persist(self) -> None:
        self.runtime_store.save(self.data)

    def _account_ref(self, subject: str) -> str:
        return opaque_id("account", subject)

    def _vehicle_identity(self, subject: str, product: dict[str, Any]) -> tuple[str, str]:
        product_id = product.get("id_s") or product.get("id") or product.get("vehicle_id")
        if product_id in (None, ""):
            raise ValueError("Tesla vehicle did not provide a stable product identifier")
        stable = str(product_id)
        return opaque_id("vehicle", subject, stable), stable

    def _require_scopes(self, tokens: TokenSet, options: dict[str, Any]) -> None:
        required = {"openid", "offline_access", "vehicle_device_data"}
        if options["include_location"]:
            required.add("vehicle_location")
        if options["enable_wake"]:
            required.add("vehicle_cmds")
        missing = required - set(tokens.scope)
        if missing:
            raise ValueError("Tesla consent is missing required scopes: " + ", ".join(sorted(missing)))
        if options["read_only"] and options["enable_wake"]:
            raise ValueError("enable_wake requires read_only=false")

    async def _refresh_tokens(self, account_ref: str, tokens: TokenSet) -> TokenSet:
        settings = OAuthSettings.from_env()
        fresh = await self.oauth_factory(settings).refresh(tokens)
        self.credentials.save_tokens(account_ref, fresh)
        return fresh

    async def _tokens(self, account_ref: str, *, force: bool = False) -> tuple[TokenSet, dict[str, dict[str, Any]]]:
        stored = self.credentials.load(account_ref)
        if stored is None:
            raise OAuthError("login_required")
        tokens, vehicles = stored
        if force or tokens.expires_at <= self.clock.time() + 60:
            tokens = await self._refresh_tokens(account_ref, tokens)
        return tokens, vehicles

    async def _list(self, tokens: TokenSet) -> list[dict[str, Any]]:
        return await self.client_factory(tokens.access_token, tokens.region).list_vehicles()

    async def configure(
        self,
        *,
        config_id: str,
        tokens: TokenSet,
        options_payload: dict[str, Any],
        reauth_config_id: str | None = None,
    ) -> dict[str, Any]:
        options = normalize_options({**options_payload, "region": tokens.region})
        self._require_scopes(tokens, options)
        account_ref = self._account_ref(tokens.subject)
        async with self.locks[account_ref]:
            self._check_config_target(reauth_config_id or config_id, account_ref)
            products = await self._list(tokens)
            self._check_config_target(reauth_config_id or config_id, account_ref)
            if not products:
                raise ValueError("Tesla account has no accessible vehicles")
            duplicate = next(
                (key for key, value in self.configs.items() if value.get("account_ref") == account_ref and key != reauth_config_id),
                None,
            )
            if duplicate:
                raise ValueError("Tesla account is already configured")
            if reauth_config_id:
                previous = self.configs.get(reauth_config_id)
                if previous is None:
                    raise ValueError("Unknown reauthentication target")
                if previous.get("account_ref") != account_ref:
                    raise ValueError("Reauthentication account mismatch")
                config_id = reauth_config_id
            old = self.configs.get(config_id, {})
            private_vehicles: dict[str, dict[str, Any]] = {}
            public_vehicles: dict[str, dict[str, Any]] = {}
            for product in products:
                vin = str(product.get("vin") or "")
                if not vin:
                    continue
                device_id, product_id = self._vehicle_identity(tokens.subject, product)
                private_vehicles[device_id] = {
                    "vin": vin,
                    "product_id": product_id,
                    "hide_private": product.get("hide_private") is True,
                }
                previous_state = old.get("vehicles", {}).get(device_id)
                config_view = {
                    "device_id": device_id,
                    "configId": config_id,
                    "region": tokens.region,
                    "vehicle_name": product.get("display_name"),
                    "include_location": options["include_location"] and product.get("hide_private") is not True,
                }
                public_vehicles[device_id] = normalize_summary_state(
                    config_view, product, previous_state, now=self.clock.now
                )
            if not private_vehicles:
                raise ValueError("Tesla account returned no usable vehicle identities")
            config = {
                "id": config_id,
                "configId": config_id,
                "config_id": config_id,
                "account_ref": account_ref,
                **options,
                "vehicles": public_vehicles,
                "updated_at": _timestamp(self.clock),
                "reauth_required": False,
            }
            # Commit credentials and public state only after all validation succeeds.
            self.credentials.save(account_ref, tokens, private_vehicles)
            self.data["owner"] = _runtime_owner()
            self.configs[config_id] = config
            self._persist()
            return config

    def validate_snapshot_entry(self, config_id: str, payload: dict[str, Any]) -> None:
        if config_id in self.pending_removals:
            raise ValueError("Tesla account removal is pending")
        for key, default in normalize_options({}).items():
            if key in payload and type(payload[key]) is not type(default):
                raise ValueError(f"Invalid type for {key}")
        if "region" in payload and payload["region"] not in {"na", "eu", "cn"}:
            raise ValueError("Unsupported Tesla Fleet API region")
        current = self.configs.get(config_id)
        options = normalize_options({**(current or {}), **payload})
        if options["read_only"] and options["enable_wake"]:
            raise ValueError("enable_wake requires read_only=false")
        if current is not None:
            stored = self.credentials.load(current["account_ref"])
            if stored is None:
                raise OAuthError("login_required")
            self._require_scopes(stored[0], options)

    async def reconfigure(self, config_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        current = self.require_config(config_id)
        options = normalize_options({**current, **payload, "region": current["region"]})
        tokens, _ = await self._tokens(current["account_ref"])
        self._require_scopes(tokens, options)
        # Validate account access and reconcile removals before changing active options.
        return await self.configure(
            config_id=config_id,
            tokens=tokens,
            options_payload=options,
            reauth_config_id=config_id,
        )

    def require_config(self, config_id: str) -> dict[str, Any]:
        config = self.configs.get(config_id)
        if config is None:
            raise ValueError("Unknown Tesla configuration")
        return config

    def _reserve(self, config: dict[str, Any], device_id: str, kind: str) -> None:
        account_ref = config["account_ref"]
        key = f"{account_ref}:{self.clock.now().date().isoformat()}"
        budgets = self.data.setdefault("budgets", {})
        entry = budgets.setdefault(key, {"requests": 0, "cached": 0, "live": 0, "wakes": 0, "last_wake": {}})
        blocked = self.data.setdefault("backoff", {}).get(f"{account_ref}:{kind}", 0)
        if blocked > self.clock.time():
            raise RequestBudgetExceeded("retry_after_active")
        limits = {
            "requests": config["request_budget_per_day"],
            "cached": config["cached_data_budget_per_day"],
            "live": config["live_data_budget_per_day"],
            "wakes": config["wake_budget_per_day"],
        }
        counter = {"cached": "cached", "live": "live", "wake": "wakes"}.get(kind)
        if entry["requests"] >= limits["requests"]:
            raise RequestBudgetExceeded("daily_request_budget_exhausted")
        if counter and entry[counter] >= limits[counter]:
            raise RequestBudgetExceeded(f"daily_{counter}_budget_exhausted")
        if kind == "wake":
            last = float(entry["last_wake"].get(device_id, 0))
            cooldown = config["wake_cooldown_minutes"] * 60
            if last and self.clock.time() - last < cooldown:
                raise RequestBudgetExceeded("wake_cooldown_active")
            entry["last_wake"][device_id] = self.clock.time()
        entry["requests"] += 1
        if counter:
            entry[counter] += 1
        self._persist()

    def _backoff(self, config: dict[str, Any], kind: str, error: TeslaAPIError) -> None:
        if error.retry_after_seconds is not None:
            self.data.setdefault("backoff", {})[f"{config['account_ref']}:{kind}"] = self.clock.time() + error.retry_after_seconds
            self._persist()

    async def _call(
        self,
        config: dict[str, Any],
        device_id: str,
        kind: str,
        operation: Callable[[TeslaClient, str], Any],
        *,
        retry_auth: bool = True,
    ) -> Any:
        self._reserve(config, device_id, kind)
        tokens, vehicles = await self._tokens(config["account_ref"])
        vehicle = vehicles.get(device_id)
        if vehicle is None:
            raise ValueError("Vehicle is no longer available to this account")
        if kind == "wake":
            # Refresh can change consent or yield while an account is removed.
            if self.require_config(config["configId"]) is not config:
                raise ValueError("Tesla configuration changed")
            self._require_scopes(tokens, config)
        client = self.client_factory(tokens.access_token, tokens.region)
        try:
            return await operation(client, str(vehicle["vin"]))
        except TeslaAPIError as exc:
            if exc.category == "authentication_required" and retry_auth:
                try:
                    fresh = await self._refresh_tokens(config["account_ref"], tokens)
                except OAuthError:
                    config["reauth_required"] = True
                    self._persist()
                    raise
                fresh_client = self.client_factory(fresh.access_token, fresh.region)
                return await operation(fresh_client, str(vehicle["vin"]))
            if exc.category == "rate_limited":
                self._backoff(config, kind, exc)
            raise

    def _degraded(self, previous: dict[str, Any], category: str) -> dict[str, Any]:
        return {
            **previous,
            "online": False,
            "reachable": False,
            "vehicleState": "auth_failed" if category in {"authentication_required", "login_required", "scope_or_consent_denied"} else ("rate_limited" if category in {"rate_limited", "retry_after_active"} or "budget" in category else "unavailable"),
            "errorCategory": category,
            "observedAt": None,
            "dataQuality": "last_known" if previous.get("lastRefreshAt") else "unavailable",
            "stale": True,
            "lastCheckedAt": _timestamp(self.clock),
        }

    async def refresh(self, config_id: str, device_id: str, *, force_live: bool = False) -> dict[str, Any]:
        config = self.require_config(config_id)
        if device_id not in config["vehicles"]:
            raise ValueError("Unknown Tesla vehicle target")
        async with self.locks[config["account_ref"]]:
            previous = config["vehicles"][device_id]
            state = previous
            try:
                _tokens, private_vehicles = await self._tokens(config["account_ref"])
                private_vehicle = private_vehicles.get(device_id, {})
                summary = await self._call(
                    config, device_id, "summary", lambda client, vin: client.vehicle_summary(vin)
                )
                location_allowed = (
                    config["include_location"]
                    and private_vehicle.get("hide_private") is not True
                    and summary.get("hide_private") is not True
                )
                view = {
                    "device_id": device_id,
                    "configId": config_id,
                    "region": config["region"],
                    "vehicle_name": previous.get("displayName"),
                    "include_location": location_allowed,
                }
                checked = self.clock.now()
                state = normalize_summary_state(view, summary, previous, now=lambda: checked)
                detail = None
                if force_live and current_online(state, checked):
                    # _call may await token rotation before either HTTP attempt.
                    async def live_if_current(client: TeslaClient, vin: str) -> dict[str, Any] | None:
                        if not current_online(state, self.clock.now()):
                            return None
                        return await client.vehicle_data(vin, include_location=state["includeLocation"])

                    detail = await self._call(config, device_id, "live", live_if_current)
                    if detail is None:
                        view["include_location"] = False
                if detail is not None:
                    state = normalize_vehicle_data_state(
                        view, summary, detail, previous, now=self.clock.now, summary_checked_at=checked,
                    )
                else:
                    try:
                        cached = await self._call(
                            config, device_id, "cached", lambda client, vin: client.vehicle_data_cached(vin)
                        )
                    except TeslaAPIError as exc:
                        if exc.category not in {"not_found", "precondition_failed"}:
                            raise
                    else:
                        state = normalize_vehicle_data_state(
                            view,
                            summary,
                            cached,
                            previous,
                            source="vehicle_data_cached",
                            now=self.clock.now,
                            summary_checked_at=checked,
                        )
                config["vehicles"][device_id] = state
                config["reauth_required"] = False
            except Exception as exc:
                category = getattr(exc, "category", str(exc) if isinstance(exc, RequestBudgetExceeded) else "integration_unavailable")
                degraded = self._degraded(state, category)
                if state is not previous or "vehicleState" in state.get("sampleTimes", {}):
                    # A failed request is not a new connectivity observation.
                    for field in ("vehicleState", "online", "reachable"):
                        degraded[field] = state[field]
                    if state is previous:
                        degraded["retainedFields"] = sorted(
                            set(state.get("retainedFields", ())) | set(state["sampleTimes"]) | {"online", "reachable"}
                        )
                config["vehicles"][device_id] = degraded
                self._persist()
                raise
            self._persist()
            return state

    async def wake(self, config_id: str, device_id: str, *, confirmed: bool, action_id: str) -> dict[str, Any]:
        if confirmed is not True:
            raise ValueError("wake_requires_explicit_confirmation")
        account_ref = self.require_config(config_id)["account_ref"]
        async with self.locks[account_ref]:
            config = self.require_config(config_id)
            if config.get("account_ref") != account_ref or device_id not in config["vehicles"]:
                raise ValueError("Unknown Tesla vehicle target")
            if config.get("read_only") is not False or config.get("enable_wake") is not True:
                raise ValueError("wake_disabled_read_only")
            if config.get("reauth_required") is not False:
                raise ValueError("wake_requires_reauthentication")
            stored = self.credentials.load(account_ref)
            if stored is None or device_id not in stored[1]:
                raise ValueError("Vehicle is no longer available to this account")
            tokens, vehicles = stored
            vehicle = vehicles[device_id]
            if (
                self._account_ref(tokens.subject) != account_ref
                or opaque_id("vehicle", tokens.subject, vehicle.get("product_id", "")) != device_id
                or not vehicle.get("vin")
            ):
                raise ValueError("Unknown Tesla vehicle target")
            self._require_scopes(tokens, config)
            return await self._wake_locked(config, device_id, action_id, vehicle)

    async def _wake_locked(
        self, config: dict[str, Any], device_id: str, action_id: str, vehicle: dict[str, Any],
    ) -> dict[str, Any]:
        state = config["vehicles"][device_id]
        state["lastAction"] = {"id": action_id, "kind": "wake_up", "status": "running", "startedAt": _timestamp(self.clock)}
        self._persist()
        try:
            acknowledgement = await self._call(
                config,
                device_id,
                "wake",
                lambda client, vin: client.wake(vin),
                retry_auth=False,
            )
            # The POST acknowledges dispatch. Only a later Fleet sample can verify it.
            after_ms = int(self.clock.now().timestamp() * 1000)
            ack_ms = acknowledgement.get("timestamp")
            seen = {ack_ms} if type(ack_ms) is int else set()
            view = {
                "device_id": device_id,
                "configId": config["configId"],
                "region": config["region"],
                "vehicle_name": state.get("displayName"),
                "include_location": config["include_location"] and state.get("includeLocation") is True,
            }
            for _ in range(6):
                await self.clock.sleep(10)
                summary = await self._call(
                    config, device_id, "summary",
                    lambda client, vin: client.vehicle_summary(vin, require_returned_vin=True),
                    retry_auth=False,
                )
                checked = self.clock.now()
                stamp = summary.get("timestamp")
                if type(stamp) is not int or stamp <= after_ms or stamp in seen:
                    continue
                # A future timestamp must not become valid by replaying it later.
                seen.add(stamp)
                product = summary.get("id_s") or summary.get("id") or summary.get("vehicle_id")
                if not product or summary.get("vin") != vehicle["vin"] or str(product) != vehicle["product_id"]:
                    continue
                verified = normalize_summary_state(view, summary, state, now=lambda: checked)
                verified["lastAction"] = state["lastAction"]
                if current_online(verified, checked):
                    break
                after_ms = max(after_ms, verified["sampleTimes"].get("vehicleState", 0))
                if verified["online"] is False and verified["sampleTimes"].get("online") == stamp:
                    # A verified negative supersedes cached online even if the next poll fails.
                    state = config["vehicles"][device_id] = verified
                    self._persist()
            else:
                raise TeslaAPIError("wake_timeout", retryable=False)
            state = verified
            state["lastCommandAt"] = _timestamp(self.clock)
            state["lastAction"] = {**state.get("lastAction", {}), "id": action_id, "kind": "wake_up", "status": "succeeded", "completedAt": _timestamp(self.clock)}
            config["vehicles"][device_id] = state
            self._persist()
            return state
        except asyncio.CancelledError:
            state["lastAction"].update(
                status="interrupted", completedAt=_timestamp(self.clock), errorCategory="wake_cancelled",
            )
            # Preserve cancellation even if the running checkpoint is all we can save.
            with suppress(Exception):
                self._persist()
            raise
        except Exception as exc:
            # Retrying the action would resend the POST even if only readback failed.
            if isinstance(exc, (TeslaAPIError, OAuthError)):
                exc.retryable = False
            state["lastAction"] = {
                **state["lastAction"],
                "status": "failed",
                "completedAt": _timestamp(self.clock),
                "errorCategory": getattr(exc, "category", "action_failed"),
            }
            self._persist()
            raise

    def _stage_removal(self, config_id: str, account: str) -> None:
        self.data.setdefault("pending_removals", {})[config_id] = account
        self.configs.pop(config_id, None)
        for name in ("budgets", "backoff"):
            self.data[name] = {
                key: value for key, value in self.data.get(name, {}).items()
                if not key.startswith(account + ":")
            }

    def remove(self, config_id: str) -> bool:
        if not self.owner_matches():
            raise ValueError("Tesla runtime owner mismatch")
        config = self.configs.get(config_id)
        account = config["account_ref"] if config else self.pending_removals.get(config_id)
        if account is None:
            if self.unclaimed_accounts():
                raise OSError("Cannot confirm removal with unclaimed Tesla credentials")
            return False
        if self.locks[account].locked():
            raise BlockingIOError("Tesla account busy")
        if any(key != config_id and row["account_ref"] == account for key, row in self.configs.items()):
            raise ValueError("Tesla account is shared by multiple configurations")

        # Neither store may lose the target's ownership proof before a retry.
        self._stage_removal(config_id, account)
        pending = self.pending_removals
        try:
            self._persist()
        except OSError:
            try:
                self.runtime_store.save_barrier(self.data["owner"], pending)
            except OSError as exc:
                raise RemovalNotRecorded from exc
            raise
        self.runtime_store.clear_barrier()
        self.credentials.remove(account)
        if self.credentials.load(account) is not None:
            raise OSError("Tesla credential deletion incomplete")
        # A previous attempt may already have deleted the private entry.
        del pending[config_id]
        try:
            self._persist()
        except Exception:
            pending[config_id] = account
            raise
        return True

    def budget_counters(self, config: dict[str, Any]) -> dict[str, int]:
        key = f"{config['account_ref']}:{self.clock.now().date().isoformat()}"
        entry = self.data.get("budgets", {}).get(key, {})
        return {name: int(entry.get(name, 0)) for name in ("requests", "cached", "live", "wakes")}
