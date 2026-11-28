from __future__ import annotations

import datetime as dt
import os
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx

from .clock import SystemClock
from .solaredge_client import (
    OFFICIAL_BASE_URL,
    SolarEdgeAuthenticationError,
    SolarEdgeContractError,
    SolarEdgeTransientError,
    _response_payload,
)

AUTHORIZE_URL = "https://connect.solaredge.com/authorize"
STATE_TTL_SECONDS = 600
MAX_PENDING_STATES = 128


@dataclass(frozen=True, slots=True, repr=False)
class OAuthTokens:
    access_token: str
    refresh_token: str
    expires_at: dt.datetime


@dataclass(frozen=True, slots=True)
class PendingAuthorization:
    config_id: str
    container_id: str
    redirect_uri: str
    created_at: dt.datetime


@dataclass(frozen=True, slots=True, repr=False)
class CompletedAuthorization:
    config_id: str
    container_id: str
    site_id: int
    tokens: OAuthTokens


class SolarEdgeOAuthClient:
    def __init__(
        self,
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        redirect_uri: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        clock: Any | None = None,
        base_url: str = OFFICIAL_BASE_URL,
        authorize_url: str = AUTHORIZE_URL,
    ) -> None:
        self.client_id = client_id or os.getenv("PIPHI_SOLAREDGE_CLIENT_ID", "")
        self.client_secret = client_secret or os.getenv("PIPHI_SOLAREDGE_CLIENT_SECRET", "")
        self.redirect_uri = redirect_uri or os.getenv("PIPHI_SOLAREDGE_REDIRECT_URI", "")
        self.base_url = base_url.rstrip("/")
        self.authorize_url = authorize_url
        self._http = http_client or httpx.AsyncClient(timeout=httpx.Timeout(15.0))
        self._owns_http = http_client is None
        self._clock = clock or SystemClock()
        self._pending: dict[str, PendingAuthorization] = {}

    def begin(self, *, config_id: str, container_id: str) -> tuple[str, str]:
        self._validate_configuration()
        self._expire_states()
        if len(self._pending) >= MAX_PENDING_STATES:
            raise SolarEdgeTransientError("Too many SolarEdge authorizations are pending.")
        state = secrets.token_urlsafe(32)
        self._pending[state] = PendingAuthorization(
            config_id=config_id,
            container_id=container_id,
            redirect_uri=self.redirect_uri,
            created_at=self._clock.now(),
        )
        query = urlencode({
            "client_id": self.client_id,
            "scope": "SITE_DATA DEVICE_DATA",
            "redirect_uri": self.redirect_uri,
            "state": state,
        })
        return f"{self.authorize_url}?{query}", state

    async def complete(self, *, state: str, code: str, site_id: int) -> CompletedAuthorization:
        self._expire_states()
        pending = self._pending.pop(state, None)
        if pending is None or not state or not code or site_id <= 0:
            raise SolarEdgeAuthenticationError("SolarEdge OAuth callback is invalid or expired.")
        try:
            response = await self._http.post(
                f"{self.base_url}/oauth2/token",
                json={
                    "grant_type": "authorization_code",
                    "code": code,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                },
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise SolarEdgeTransientError("Could not exchange SolarEdge authorization.") from exc
        if response.status_code == 400:
            raise SolarEdgeAuthenticationError("SolarEdge rejected the one-use authorization code.")
        payload = _response_payload(response)
        access = str(payload.get("access_token") or "")
        refresh = str(payload.get("refresh_token") or "")
        if not access or not refresh:
            raise SolarEdgeContractError("SolarEdge token exchange omitted the token pair.")
        expires_at = self._clock.now() + dt.timedelta(seconds=max(int(payload.get("expires_in") or 7200), 1))
        return CompletedAuthorization(
            config_id=pending.config_id,
            container_id=pending.container_id,
            site_id=site_id,
            tokens=OAuthTokens(access, refresh, expires_at),
        )

    async def revoke(self, access_token: str) -> None:
        self._validate_configuration()
        try:
            response = await self._http.post(
                f"{self.base_url}/oauth2/revoke-token",
                json={
                    "token": access_token,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                },
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise SolarEdgeTransientError("Could not revoke SolarEdge authorization.") from exc
        if response.status_code == 400:
            raise SolarEdgeAuthenticationError("SolarEdge rejected the revocation request.")
        if response.status_code >= 400:
            _response_payload(response)

    def _validate_configuration(self) -> None:
        if not self.client_id or not self.client_secret or not self.redirect_uri:
            raise SolarEdgeAuthenticationError("SolarEdge OAuth application settings are not configured.")
        parsed = urlparse(self.redirect_uri)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise SolarEdgeAuthenticationError("SolarEdge OAuth redirect URI is invalid.")

    def _expire_states(self) -> None:
        cutoff = self._clock.now() - dt.timedelta(seconds=STATE_TTL_SECONDS)
        self._pending = {
            state: pending for state, pending in self._pending.items() if pending.created_at >= cutoff
        }

    async def close(self) -> None:
        self._pending.clear()
        if self._owns_http:
            await self._http.aclose()
