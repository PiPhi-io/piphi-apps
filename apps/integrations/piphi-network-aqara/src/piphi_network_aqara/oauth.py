from __future__ import annotations

import os
import secrets
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlencode

import httpx

from .cloud.client import DEFAULT_API_DOMAINS
from .cloud.models import AqaraAuthTokens
from .settings import reject_legacy_switches

FLOW_TTL_SECONDS = 600.0
MAX_FLOWS = 32


class AqaraOAuthError(RuntimeError):
    def __init__(self, category: str, *, retryable: bool = False) -> None:
        super().__init__(f"Aqara OAuth failed ({category})")
        self.category = category
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class AqaraOAuthSettings:
    app_id: str
    app_key: str
    key_id: str
    redirect_uri: str

    @classmethod
    def from_env(cls) -> "AqaraOAuthSettings":
        values = {
            "app_id": os.getenv("PIPHI_AQARA_APP_ID", "").strip(),
            "app_key": os.getenv("PIPHI_AQARA_APP_KEY", "").strip(),
            "key_id": os.getenv("PIPHI_AQARA_KEY_ID", "").strip(),
            "redirect_uri": os.getenv("PIPHI_AQARA_REDIRECT_URI", "").strip(),
        }
        if not all(values.values()):
            raise AqaraOAuthError("provider_credentials_not_configured")
        if not values["redirect_uri"].startswith("https://"):
            raise AqaraOAuthError("invalid_redirect_uri")
        return cls(**values)


@dataclass(frozen=True, slots=True)
class AqaraOAuthFlow:
    state: str
    region: str
    reauth_config_id: str | None
    expires_at: float


class AqaraOAuthFlowStore:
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
        self._flows: dict[str, AqaraOAuthFlow] = {}
        self._sessions: dict[str, tuple[AqaraAuthTokens, str, str | None, float]] = {}

    def _purge(self) -> None:
        now = self.clock()
        self._flows = {key: value for key, value in self._flows.items() if value.expires_at > now}
        self._sessions = {key: value for key, value in self._sessions.items() if value[3] > now}

    def start(
        self,
        settings: AqaraOAuthSettings,
        *,
        region: str,
        reauth_config_id: str | None = None,
    ) -> dict[str, str]:
        normalized_region = str(region).strip().lower()
        domain = DEFAULT_API_DOMAINS.get(normalized_region)
        if not domain:
            raise AqaraOAuthError("unsupported_region")
        self._purge()
        while len(self._flows) >= self.max_flows:
            self._flows.pop(next(iter(self._flows)))
        state = secrets.token_urlsafe(32)
        self._flows[state] = AqaraOAuthFlow(
            state=state,
            region=normalized_region,
            reauth_config_id=reauth_config_id,
            expires_at=self.clock() + self.ttl_seconds,
        )
        query = urlencode(
            {
                "client_id": settings.app_id,
                "response_type": "code",
                "redirect_uri": settings.redirect_uri,
                "state": state,
            }
        )
        return {"authorization_url": f"https://{domain}/v3.0/open/authorize?{query}", "state": state}

    def consume_state(self, state: str) -> AqaraOAuthFlow:
        self._purge()
        flow = self._flows.pop(str(state), None)
        if flow is None:
            raise AqaraOAuthError("invalid_or_expired_state")
        return flow

    def complete(self, flow: AqaraOAuthFlow, tokens: AqaraAuthTokens) -> str:
        handle = "session-" + secrets.token_urlsafe(24)
        self._sessions[handle] = (
            tokens,
            flow.region,
            flow.reauth_config_id,
            self.clock() + self.ttl_seconds,
        )
        return handle

    def consume_session(self, handle: str) -> tuple[AqaraAuthTokens, str, str | None]:
        self._purge()
        value = self._sessions.pop(str(handle), None)
        if value is None:
            raise AqaraOAuthError("invalid_or_expired_oauth_session")
        return value[0], value[1], value[2]

    def clear(self) -> None:
        self._flows.clear()
        self._sessions.clear()


oauth_flows = AqaraOAuthFlowStore()


@dataclass(slots=True)
class AqaraOAuthClient:
    settings: AqaraOAuthSettings
    transport: httpx.AsyncBaseTransport | None = None
    timeout_seconds: float = 15.0

    async def exchange_code(self, code: str, flow: AqaraOAuthFlow) -> AqaraAuthTokens:
        reject_legacy_switches()
        domain = DEFAULT_API_DOMAINS[flow.region]
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=self.timeout_seconds) as client:
                response = await client.post(
                    f"https://{domain}/v3.0/open/access_token",
                    data={
                        "client_id": self.settings.app_id,
                        "client_secret": self.settings.app_key,
                        "redirect_uri": self.settings.redirect_uri,
                        "grant_type": "authorization_code",
                        "code": str(code),
                    },
                )
        except httpx.TimeoutException as exc:
            raise AqaraOAuthError("oauth_timeout", retryable=True) from exc
        except httpx.TransportError as exc:
            raise AqaraOAuthError("oauth_transport_unavailable", retryable=True) from exc
        try:
            body = response.json()
        except ValueError:
            body = {}
        payload: dict[str, Any] = body if isinstance(body, dict) else {}
        detail = str(payload.get("error") or payload.get("message") or "").lower()
        if response.status_code in {401, 403} or "invalid_grant" in detail:
            raise AqaraOAuthError("authorization_rejected")
        if response.status_code >= 500:
            raise AqaraOAuthError("oauth_vendor_unavailable", retryable=True)
        if response.status_code >= 400:
            raise AqaraOAuthError("oauth_request_rejected")
        tokens = AqaraAuthTokens(
            access_token=str(payload.get("access_token") or "").strip(),
            refresh_token=str(payload.get("refresh_token") or "").strip() or None,
            open_id=str(payload.get("openId") or payload.get("open_id") or "").strip(),
            expires_in=_positive_int(payload.get("expires_in")),
        )
        if not tokens.access_token or not tokens.refresh_token or not tokens.open_id or not tokens.expires_in:
            raise AqaraOAuthError("invalid_token_response")
        return tokens


def _positive_int(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None
