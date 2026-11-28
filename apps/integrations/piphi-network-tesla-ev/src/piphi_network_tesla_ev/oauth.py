from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlencode

import httpx

from .persistence import TokenSet

AUTHORIZE_URL = "https://auth.tesla.com/oauth2/v3/authorize"
TOKEN_URL = "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"
REVOCATION_URL = "https://auth.tesla.com/user/revoke/consent"
BASE_SCOPES = ("openid", "offline_access", "vehicle_device_data")
FLOW_TTL_SECONDS = 600.0
MAX_FLOWS = 32


class OAuthError(RuntimeError):
    def __init__(self, category: str, *, retryable: bool = False) -> None:
        super().__init__(f"Tesla OAuth failed ({category})")
        self.category = category
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class OAuthSettings:
    client_id: str
    client_secret: str
    redirect_uri: str

    @classmethod
    def from_env(cls) -> "OAuthSettings":
        values = {
            "client_id": os.getenv("PIPHI_TESLA_CLIENT_ID", "").strip(),
            "client_secret": os.getenv("PIPHI_TESLA_CLIENT_SECRET", "").strip(),
            "redirect_uri": os.getenv("PIPHI_TESLA_REDIRECT_URI", "").strip(),
        }
        if not all(values.values()):
            raise OAuthError("provider_credentials_not_configured")
        if (
            not values["redirect_uri"].startswith("https://")
            and os.getenv("PIPHI_TESLA_FAKE_FLEET") != "release-qualification-v1"
        ):
            raise OAuthError("invalid_redirect_uri")
        return cls(**values)


@dataclass(frozen=True, slots=True)
class OAuthFlow:
    flow_id: str
    state: str
    verifier: str
    region: str
    scopes: tuple[str, ...]
    reauth_config_id: str | None
    expires_at: float


class OAuthFlowStore:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        ttl_seconds: float = FLOW_TTL_SECONDS,
        max_flows: int = MAX_FLOWS,
    ) -> None:
        self.clock = clock
        self.ttl_seconds = ttl_seconds
        self.max_flows = max_flows
        self._flows: dict[str, OAuthFlow] = {}
        self._completed: dict[str, tuple[TokenSet, str | None, float]] = {}

    def _purge(self) -> None:
        now = self.clock()
        self._flows = {key: value for key, value in self._flows.items() if value.expires_at > now}
        self._completed = {key: value for key, value in self._completed.items() if value[2] > now}

    def start(
        self,
        settings: OAuthSettings,
        *,
        region: str,
        include_location: bool,
        enable_wake: bool,
        reauth_config_id: str | None = None,
    ) -> dict[str, str]:
        if region not in {"na", "eu", "cn"}:
            raise OAuthError("unsupported_region")
        self._purge()
        while len(self._flows) >= self.max_flows:
            self._flows.pop(next(iter(self._flows)))
        flow_id = "oauth-" + secrets.token_urlsafe(18)
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        scopes = list(BASE_SCOPES)
        if include_location:
            scopes.append("vehicle_location")
        if enable_wake:
            scopes.append("vehicle_cmds")
        flow = OAuthFlow(
            flow_id, state, verifier, region, tuple(scopes), reauth_config_id,
            self.clock() + self.ttl_seconds,
        )
        self._flows[state] = flow
        query = urlencode(
            {
                "response_type": "code",
                "client_id": settings.client_id,
                "redirect_uri": settings.redirect_uri,
                "scope": " ".join(scopes),
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "prompt_missing_scopes": "true",
                "require_requested_scopes": "true",
            }
        )
        return {"flow_id": flow_id, "authorization_url": f"{AUTHORIZE_URL}?{query}"}

    def consume_state(self, state: str) -> OAuthFlow:
        self._purge()
        flow = self._flows.pop(state, None)
        if flow is None:
            raise OAuthError("invalid_or_expired_state")
        return flow

    def complete(self, flow: OAuthFlow, tokens: TokenSet) -> str:
        handle = "session-" + secrets.token_urlsafe(24)
        self._completed[handle] = (tokens, flow.reauth_config_id, self.clock() + self.ttl_seconds)
        return handle

    def consume_session(self, handle: str) -> tuple[TokenSet, str | None]:
        self._purge()
        value = self._completed.pop(handle, None)
        if value is None:
            raise OAuthError("invalid_or_expired_oauth_session")
        return value[0], value[1]

    def clear(self) -> None:
        self._flows.clear()
        self._completed.clear()


def _jwt_claims(token: str) -> dict[str, Any]:
    try:
        segment = token.split(".")[1]
        payload = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
        value = json.loads(payload)
    except (IndexError, ValueError, json.JSONDecodeError) as exc:
        raise OAuthError("invalid_access_token") from exc
    if not isinstance(value, dict):
        raise OAuthError("invalid_access_token")
    return value


def parse_token_response(payload: dict[str, Any], *, region: str, now: float) -> TokenSet:
    access = payload.get("access_token")
    refresh = payload.get("refresh_token")
    if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
        raise OAuthError("invalid_token_response")
    claims = _jwt_claims(access)
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise OAuthError("invalid_access_token")
    raw_scope = payload.get("scope", claims.get("scp", ()))
    scopes = tuple(raw_scope.split()) if isinstance(raw_scope, str) else tuple(str(item) for item in raw_scope)
    missing = set(BASE_SCOPES) - set(scopes)
    if missing:
        raise OAuthError("required_scope_denied")
    token_region = str(claims.get("ou_code") or region).lower()
    if token_region not in {"na", "eu", "cn"}:
        token_region = region
    expires_in = payload.get("expires_in", 3600)
    if not isinstance(expires_in, (int, float)) or expires_in <= 0:
        raise OAuthError("invalid_token_response")
    return TokenSet(access, refresh, now + float(expires_in), scopes, subject, token_region)


@dataclass(slots=True)
class TeslaOAuthClient:
    settings: OAuthSettings
    transport: httpx.AsyncBaseTransport | None = None
    timeout: float = 15.0
    wall_clock: Callable[[], float] = time.time

    async def _token(self, data: dict[str, str], *, region: str) -> TokenSet:
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=self.timeout) as client:
                response = await client.post(TOKEN_URL, data=data)
        except httpx.TimeoutException as exc:
            raise OAuthError("oauth_timeout", retryable=True) from exc
        except httpx.TransportError as exc:
            raise OAuthError("oauth_transport_unavailable", retryable=True) from exc
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        body = payload if isinstance(payload, dict) else {}
        detail = str(body.get("error") or body.get("error_description") or "").lower()
        if response.status_code == 401 or "login_required" in detail:
            raise OAuthError("login_required")
        if response.status_code >= 500:
            raise OAuthError("oauth_vendor_unavailable", retryable=True)
        if response.status_code >= 400:
            raise OAuthError("oauth_request_rejected")
        return parse_token_response(body, region=region, now=self.wall_clock())

    async def exchange_code(self, code: str, flow: OAuthFlow) -> TokenSet:
        return await self._token(
            {
                "grant_type": "authorization_code",
                "client_id": self.settings.client_id,
                "client_secret": self.settings.client_secret,
                "code": code,
                "code_verifier": flow.verifier,
                "audience": _audience(flow.region),
                "redirect_uri": self.settings.redirect_uri,
                "scope": " ".join(flow.scopes),
            },
            region=flow.region,
        )

    async def refresh(self, tokens: TokenSet) -> TokenSet:
        refreshed = await self._token(
            {
                "grant_type": "refresh_token",
                "client_id": self.settings.client_id,
                "refresh_token": tokens.refresh_token,
            },
            region=tokens.region,
        )
        if refreshed.subject != tokens.subject:
            raise OAuthError("account_mismatch")
        return refreshed


def _audience(region: str) -> str:
    from .tesla import resolve_fleet_api_base_url

    return resolve_fleet_api_base_url(region)


def revocation_url(settings: OAuthSettings, return_url: str) -> str:
    return f"{REVOCATION_URL}?{urlencode({'revoke_client_id': settings.client_id, 'back_url': return_url})}"
