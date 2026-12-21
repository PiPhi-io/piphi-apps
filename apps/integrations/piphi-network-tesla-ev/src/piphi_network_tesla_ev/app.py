from __future__ import annotations

import hashlib
import hmac
import json
import os
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from piphi_runtime_kit_python import (
    AutomationActionRequest,
    AutomationActionResult,
    AutomationRegistry,
    SQLiteAutomationIdempotencyStore,
    build_config_apply_response,
    build_config_remove_response,
    create_runtime_starter,
    schedule_telemetry_delivery,
)
from piphi_runtime_kit_python.fastapi import (
    dispatch_automation_action_from_fastapi,
    sync_runtime_auth_from_fastapi_payload,
    sync_runtime_auth_from_fastapi_request,
)

from .oauth import OAuthError, OAuthFlowStore, OAuthSettings, TeslaOAuthClient, revocation_url
from .persistence import CredentialStore, RuntimeStore
from .security import install_log_scrubbing, redact
from .service import RemovalNotRecorded, RequestBudgetExceeded, TeslaService
from .tesla import TeslaAPIError, TeslaClient, telemetry_batches

if "PIPHI_TESLA_FAKE_FLEET" in os.environ:
    raise RuntimeError("PIPHI_TESLA_FAKE_FLEET is unsupported; refusing to start")

INTEGRATION_ID = "piphi-network-tesla-ev"
INTEGRATION_NAME = "PiPhi Network Tesla EV"
INTEGRATION_VERSION = "0.3.0"
PACKAGE_ROOT = Path(__file__).resolve().parent
SOURCE_ROOT = PACKAGE_ROOT.parent
MANIFEST_PATH = PACKAGE_ROOT / "manifest.json" if (PACKAGE_ROOT / "manifest.json").exists() else SOURCE_ROOT / "manifest.json"
BEHAVIORS_PATH = PACKAGE_ROOT / "behaviors.json" if (PACKAGE_ROOT / "behaviors.json").exists() else SOURCE_ROOT / "behaviors.json"
DATA_ROOT = Path(os.getenv("PIPHI_TESLA_DATA_DIR", "/var/lib/piphi/tesla-ev"))
DATA_ROOT.mkdir(parents=True, exist_ok=True)

service = TeslaService(
    credentials=CredentialStore(DATA_ROOT / "credentials.json"),
    runtime_store=RuntimeStore(DATA_ROOT / "runtime.json"),
    client_factory=TeslaClient,
    oauth_factory=TeslaOAuthClient,
)

starter = create_runtime_starter(
    integration_id=INTEGRATION_ID,
    integration_name=INTEGRATION_NAME,
    version=INTEGRATION_VERSION,
)
runtime = starter.runtime
registry = starter.registry
telemetry = starter.telemetry_client
automation_registry = AutomationRegistry(
    idempotency_store=SQLiteAutomationIdempotencyStore(
        Path(os.getenv("PIPHI_AUTOMATION_LEDGER_PATH", DATA_ROOT / "automation-actions.sqlite3"))
    )
)

oauth_flows = OAuthFlowStore(clock=service.clock.monotonic)

SUPPORTED_COMMANDS = {"refresh", "wake_up"}
COMMAND_ALIASES = {"tesla.refresh": "refresh", "refresh_readings": "refresh"}
SUPPORTED_CAPABILITIES = {"action.refresh", "action.wake_up", "device.refresh", "tesla.refresh", "tesla.vehicle_state", "tesla.wake"}


def _manifest() -> dict[str, Any]:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def _string(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _check_payload_owner(payload: dict[str, Any]) -> None:
    for name, aliases in (
        ("PIPHI_CONTAINER_ID", ("container_id", "containerId")),
        ("PIPHI_INTEGRATION_ID", ("integration_id", "integrationId")),
    ):
        expected = os.getenv(name, "").strip()
        if expected and any(payload[key] != expected for key in aliases if key in payload):
            raise ValueError("Conflicting Tesla runtime owner")


def _config_id(payload: dict[str, Any]) -> str:
    _check_payload_owner(payload)
    value = _string(payload.get("configId")) or _string(payload.get("config_id")) or _string(payload.get("id"))
    if not value:
        raise ValueError("Missing configId")
    if any(payload[key] != value for key in ("id", "configId", "config_id") if key in payload):
        raise ValueError("Conflicting Tesla configuration ID")
    return value


def _removal_target(payload: dict[str, Any]) -> str:
    config_id = _config_id(payload)
    if "config" in payload:
        nested = payload["config"]
        if not isinstance(nested, dict) or _config_id(nested) != config_id:
            raise ValueError("Invalid nested Tesla configuration")
    return config_id


def _remove_config(config_id: str) -> bool:
    try:
        return service.remove(config_id)
    except RemovalNotRecorded:
        raise HTTPException(503, "Durable removal not confirmed; repair storage and retry before restart") from None
    except OSError:
        raise HTTPException(503, "Tesla account removal unavailable; retry") from None
    finally:
        if config_id not in service.configs:
            registry.remove(config_id)


def _failure(exc: Exception) -> tuple[str, bool, int]:
    if isinstance(exc, TeslaAPIError):
        status = 401 if exc.category == "authentication_required" else (exc.status_code or 503)
        return exc.category, exc.retryable, status
    if isinstance(exc, OAuthError):
        return exc.category, exc.retryable, 401 if exc.category in {"login_required", "account_mismatch"} else 503
    if isinstance(exc, RequestBudgetExceeded):
        return str(exc), False, 429
    if isinstance(exc, ValueError):
        return str(exc), False, 400
    return "integration_unavailable", False, 503


def _sync_registry(config_id: str) -> None:
    config = service.require_config(config_id)
    entry = {
        "config_id": config_id,
        "configId": config_id,
        "device_id": config["account_ref"],
        "deviceId": config["account_ref"],
        "display_name": "Tesla account",
        "region": config["region"],
        "config": {key: value for key, value in config.items() if key != "vehicles"},
        "latest_state": {"vehicles": config["vehicles"]},
        "last_updated": config["updated_at"],
    }
    registry.set(config_id, entry)
    registry.update_state(config_id, entry["latest_state"], device_id=config["account_ref"])


for _config in service.configs:
    _sync_registry(_config)


async def _telemetry(config_id: str, device_id: str, state: dict[str, Any]) -> None:
    for timestamp, metrics, units in telemetry_batches(state):
        schedule_telemetry_delivery(
            process_state=runtime.process_state,
            telemetry_client=telemetry,
            auth_context=runtime.auth,
            config_id=config_id,
            device_id=device_id,
            container_id=None,
            metrics=metrics,
            units=units,
            timestamp=timestamp,
        )


def _target(payload: dict[str, Any]) -> tuple[str, str]:
    target = payload.get("target") if isinstance(payload.get("target"), dict) else {}
    config_id = _string(payload.get("config_id")) or _string(payload.get("configId")) or _string(target.get("config_id"))
    if not config_id and len(service.configs) == 1:
        config_id = next(iter(service.configs))
    if not config_id:
        raise ValueError("A Tesla config target is required")
    device_id = _string(payload.get("device_id")) or _string(target.get("device_id"))
    config = service.require_config(config_id)
    if not device_id and len(config["vehicles"]) == 1:
        device_id = next(iter(config["vehicles"]))
    if not device_id or device_id not in config["vehicles"]:
        raise ValueError("A valid Tesla vehicle target is required")
    return config_id, device_id


async def execute_action(action: AutomationActionRequest) -> AutomationActionResult:
    extras = action.model_extra or {}
    payload = {**extras, "config_id": action.config_id, "device_id": action.device_id}
    action_id = (
        action.command_id
        or action.idempotency_key
        or "action-" + hashlib.sha256(
            json.dumps(redact(payload), sort_keys=True, default=str).encode()
        ).hexdigest()[:20]
    )
    try:
        config_id, device_id = _target(payload)
        if action.command == "refresh":
            state = await service.refresh(config_id, device_id, force_live=action.args.get("force_live") is True)
        elif action.command == "wake_up":
            state = await service.wake(
                config_id,
                device_id,
                confirmed=action.args.get("confirm_wake") is True,
                action_id=action_id,
            )
        else:
            raise ValueError("Unsupported command")
        _sync_registry(config_id)
        await _telemetry(config_id, device_id, state)
    except Exception as exc:
        category, retryable, status = _failure(exc)
        return AutomationActionResult.failure(category, retryable=retryable, metadata={"status_code": status, "error_category": category})
    return AutomationActionResult.success(
        {
            "ok": True,
            "command": action.command,
            "configId": config_id,
            "deviceId": device_id,
            "actionId": action_id,
            "status": "succeeded",
            **({"refreshOutcome": state["dataQuality"]} if action.command == "refresh" else {}),
            "state": redact(state),
        }
    )


for _command in sorted(SUPPORTED_COMMANDS):
    automation_registry.action(_command)(execute_action)


async def refresh_all_state() -> dict[str, Any]:
    observations = []
    incomplete = set()
    for config_id, config in list(service.configs.items()):
        for device_id in list(config["vehicles"]):
            try:
                state = await service.refresh(config_id, device_id)
            except Exception:
                incomplete.add("failed")
            else:
                if state["observedAt"]:
                    observations.append(state["observedAt"])
                else:
                    incomplete.add(state["dataQuality"])
        _sync_registry(config_id)
    if incomplete or not observations:
        if observations:
            status = "partial"
        elif "failed" in incomplete or len(incomplete) > 1:
            status = "failed"
        else:
            status = next(iter(incomplete), "unavailable")
        return {"performed": False, "status": status, "source": "vehicle_data_cached",
                "error": "No complete set of timestamped Fleet readings was obtained."}
    return {"performed": True, "status": "refreshed", "source": "vehicle_data_cached",
            "observed_at": max(observations, key=datetime.fromisoformat)}


starter.state.provide(refresh_all_state, source=INTEGRATION_ID)


def create_app() -> FastAPI:
    install_log_scrubbing()
    application = FastAPI(title=INTEGRATION_NAME, version=INTEGRATION_VERSION)

    @application.middleware("http")
    async def require_runtime_auth(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.url.path in {"/health", "/oauth/callback"}:
            return await call_next(request)
        expected = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
        container_id = os.getenv("PIPHI_CONTAINER_ID", "").strip()
        if not expected or (os.getenv("PIPHI_RUNTIME_MODE") == "managed" and not container_id):
            return JSONResponse(status_code=503, content={"detail": "runtime authentication is not configured"})
        supplied = request.headers.getlist("X-PiPhi-Integration-Token")
        if (
            not service.owner_matches()
            or len(supplied) != 1
            or not hmac.compare_digest(supplied[0].encode(), expected.encode())
            or (container_id and request.headers.getlist("X-Container-Id") != [container_id])
        ):
            return JSONResponse(status_code=401, content={"detail": "invalid runtime authentication"})
        return await call_next(request)

    @application.exception_handler(ValueError)
    async def value_error_handler(_request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"ok": False, "error_category": "invalid_request", "reason": str(redact(str(exc)))})

    @application.exception_handler(TeslaAPIError)
    @application.exception_handler(OAuthError)
    async def upstream_error_handler(_request: Request, exc: Exception) -> JSONResponse:
        category, retryable, status = _failure(exc)
        return JSONResponse(status_code=status, content={"ok": False, "error_category": category, "retryable": retryable})

    @application.get("/health")
    async def health() -> Any:
        return starter.health_response(metadata={"active_configs": len(service.configs), "qualification_mode": "production"})

    @application.get("/manifest.json")
    async def manifest() -> dict[str, Any]:
        return _manifest()

    @application.get("/behaviors.json")
    async def behaviors() -> Any:
        return json.loads(BEHAVIORS_PATH.read_text(encoding="utf-8"))

    @application.get("/ui-config")
    @application.get("/ui")
    async def ui() -> dict[str, Any]:
        return {"schema": _manifest()["config"]["schema"], "oauth_start_endpoint": "/oauth/start"}

    @application.post("/oauth/start")
    async def oauth_start(payload: dict[str, Any], request: Request) -> dict[str, str]:
        sync_runtime_auth_from_fastapi_payload(runtime, request, payload)
        settings = OAuthSettings.from_env()
        region = _string(payload.get("region")) or "na"
        if region not in {"na", "eu", "cn"}:
            raise ValueError("Unsupported Tesla Fleet API region")
        return oauth_flows.start(
            settings,
            region=region,
            include_location=payload.get("include_location") is True,
            enable_wake=payload.get("enable_wake") is True,
            reauth_config_id=_string(payload.get("reauth_config_id")),
        )

    @application.get("/oauth/callback")
    async def oauth_callback(state: str = Query(...), code: str = Query(...)) -> dict[str, Any]:
        flow = oauth_flows.consume_state(state)
        tokens = await service.oauth_factory(OAuthSettings.from_env()).exchange_code(code, flow)
        session = oauth_flows.complete(flow, tokens)
        return {"ok": True, "oauth_session": session, "next": "/config"}

    @application.post("/config")
    async def configure(payload: dict[str, Any], request: Request) -> Any:
        config_id = _config_id(payload)
        sync_runtime_auth_from_fastapi_payload(runtime, request, payload)
        session = _string(payload.get("oauth_session"))
        if session:
            tokens, reauth_target = oauth_flows.consume_session(session)
            config = await service.configure(
                config_id=config_id,
                tokens=tokens,
                options_payload=payload,
                reauth_config_id=reauth_target,
            )
        else:
            config = await service.reconfigure(config_id, payload)
        _sync_registry(config["configId"])
        return build_config_apply_response(
            config_id=config["configId"],
            container_id=_string(payload.get("containerId")) or _string(payload.get("container_id")),
            metadata={"account_handle": config["account_ref"], "vehicle_count": len(config["vehicles"]), "region": config["region"], "read_only": config["read_only"]},
        )

    @application.post("/configs/sync")
    @application.post("/config/sync")
    async def sync_configs(payload: dict[str, Any], request: Request) -> dict[str, Any]:
        _check_payload_owner(payload)
        rows = payload.get("configs")
        if not isinstance(rows, list):
            raise ValueError("configs must be a list")
        snapshot: dict[str, dict[str, Any]] = {}
        for raw in rows:
            if not isinstance(raw, dict):
                raise ValueError("Each Tesla configuration must be an object")
            config_id = _config_id(raw)
            if config_id in snapshot:
                raise ValueError("Duplicate Tesla configuration ID")
            service.validate_snapshot_entry(config_id, raw)
            snapshot[config_id] = raw

        if service.unclaimed_accounts() and (not snapshot or set(snapshot) != set(service.configs)):
            raise HTTPException(503, "Tesla ownership unresolved; recover the matching runtime state")
        sync_runtime_auth_from_fastapi_payload(runtime, request, payload)
        active = set(service.configs) | set(service.pending_removals)
        applied: list[str] = []
        skipped: list[str] = []
        for config_id, raw in snapshot.items():
            if config_id not in service.configs:
                skipped.append(config_id)
                continue
            await service.reconfigure(config_id, raw)
            _sync_registry(config_id)
            applied.append(config_id)
            active.discard(config_id)
        removed = [config_id for config_id in active if _remove_config(config_id)]
        return {"ok": True, "generation": payload.get("generation"), "applied_config_ids": applied, "removed_config_ids": removed, "skipped_config_ids": skipped}

    @application.post("/deconfigure")
    async def deconfigure(payload: dict[str, Any]) -> Any:
        config_id = _removal_target(payload)
        removed = _remove_config(config_id)
        return build_config_remove_response(config_id=config_id, removed=removed)

    @application.post("/deconfigure/{config_id}")
    async def deconfigure_path(config_id: str) -> Any:
        removed = _remove_config(config_id)
        return build_config_remove_response(config_id=config_id, removed=removed)

    @application.post("/oauth/revoke")
    async def revoke(payload: dict[str, Any]) -> dict[str, Any]:
        config_id = _removal_target(payload)
        settings = OAuthSettings.from_env()
        return_to = _string(payload.get("return_url")) or "https://piphi.io"
        removed = _remove_config(config_id)
        return {"ok": removed, "local_credentials_removed": removed, "provider_revocation_url": revocation_url(settings, return_to)}

    @application.get("/state")
    async def state(refresh: bool = Query(False), refresh_request_id: str | None = Query(None)) -> dict[str, Any]:
        receipt = await refresh_all_state() if refresh else None
        return {
            "ok": receipt is None or receipt["performed"],
            **({"refresh": {"request_id": refresh_request_id, **receipt}} if receipt else {}),
            "refresh_request_id": refresh_request_id,
            "summary": {"activeConfigCount": len(service.configs)},
            "entries": {
                config_id: {
                    "config_id": config_id,
                    "account_handle": config["account_ref"],
                    "region": config["region"],
                    "reauth_required": config["reauth_required"],
                    "vehicles": redact(config["vehicles"]),
                }
                for config_id, config in service.configs.items()
            },
        }

    @application.get("/entities")
    async def entities() -> dict[str, Any]:
        manifest_payload = _manifest()
        values: list[dict[str, Any]] = []
        for config_id, config in service.configs.items():
            for device_id, state in config["vehicles"].items():
                capabilities = [
                    key for key, value in manifest_payload["capabilities"].items()
                    if value.get("kind") == "sensor" and (state.get("includeLocation") or key not in {"latitude", "longitude", "heading_degrees", "speed_mph"})
                ]
                commands = [{"id": "refresh", "label": "Refresh cached data"}]
                if not config["read_only"] and config["enable_wake"]:
                    commands.append({"id": "wake_up", "label": "Wake Up"})
                values.append({"id": device_id, "name": state["displayName"], "configId": config_id, "deviceId": device_id, "deviceType": "vehicle", "deviceClass": "electric_vehicle", "entityType": "sensor", "capabilities": capabilities, "available_commands": commands, "metadata": {"account_handle": config["account_ref"], "region": config["region"], "vehicle_state": state.get("vehicleState"), "data_quality": state.get("dataQuality")}})
        return {"entities": values, "capabilities": manifest_payload["capabilities"], "commands": manifest_payload["commands"]}

    @application.get("/events")
    async def events() -> dict[str, Any]:
        return {"events": redact(list(registry.recent_events))}

    @application.get("/diagnostics")
    async def diagnostics() -> Any:
        return starter.diagnostics_response(
            diagnostics={
                "active_config_count": len(service.configs),
                "accounts": [
                    {
                        "account_handle": config["account_ref"],
                        "region": config["region"],
                        "vehicle_count": len(config["vehicles"]),
                        "reauth_required": config["reauth_required"],
                        "budget": service.budget_counters(config),
                        "states": [state.get("vehicleState") for state in config["vehicles"].values()],
                        "data_quality": [state.get("dataQuality") for state in config["vehicles"].values()],
                    }
                    for config in service.configs.values()
                ],
                "qualification": {"simulator": False, "live_account": False},
            }
        )

    @application.post("/discover")
    @application.post("/discovery")
    async def discover(_payload: dict[str, Any]) -> Any:
        raise HTTPException(status_code=409, detail="Use /oauth/start; Tesla account discovery requires delegated OAuth consent")

    @application.get("/discover")
    @application.get("/discovery")
    async def discover_get() -> Any:
        raise HTTPException(status_code=405, detail="Use authenticated POST /oauth/start")

    @application.post("/command")
    async def command(payload: dict[str, Any], request: Request) -> Any:
        sync_runtime_auth_from_fastapi_request(runtime, request)
        raw = _string(payload.get("command"))
        command_name = COMMAND_ALIASES.get(raw or "", raw or "")
        if command_name not in SUPPORTED_COMMANDS:
            raise ValueError("Unsupported command")
        requested = [payload.get("capability"), *(payload.get("capability_requirements") or [])]
        if any(item and item not in SUPPORTED_CAPABILITIES for item in requested):
            raise ValueError("Unsupported capability")
        config_id, device_id = _target(payload)
        params = payload.get("params") or payload.get("args") or {}
        result = await dispatch_automation_action_from_fastapi(
            automation_registry,
            request,
            {**payload, "command": command_name, "config_id": config_id, "device_id": device_id, "args": params if isinstance(params, dict) else {}},
        )
        if not result.ok:
            raise HTTPException(status_code=int(result.metadata.get("status_code") or 503), detail=result.error)
        return {**result.result, "replayed": result.replayed}

    @application.exception_handler(Exception)
    async def unhandled(_request: Request, exc: Exception) -> JSONResponse:
        if isinstance(exc, HTTPException):
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
        return JSONResponse(status_code=500, content={"ok": False, "error_category": "integration_unavailable"})

    return application


app = create_app()
