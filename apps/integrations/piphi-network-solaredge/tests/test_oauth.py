from __future__ import annotations

import datetime as dt
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from solar_edge.clock import FrozenClock
from solar_edge.oauth import SolarEdgeOAuthClient
from solar_edge.solaredge_client import SolarEdgeAuthenticationError

NOW = dt.datetime(2026, 11, 28, tzinfo=dt.timezone.utc)


@pytest.mark.anyio
async def test_authorization_state_callback_exchange_rotation_and_revocation_contract() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "access", "refresh_token": "refresh", "expires_in": 7200})
        return httpx.Response(200, json={})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    oauth = SolarEdgeOAuthClient(
        client_id="client", client_secret="secret", redirect_uri="https://core.example/oauth/callback",
        http_client=http, clock=FrozenClock(NOW), base_url="https://monitoringapi.solaredge.com/v2",
    )
    url, state = oauth.begin(config_id="config-one", container_id="container-one")
    query = parse_qs(urlparse(url).query)
    assert query == {
        "client_id": ["client"], "scope": ["SITE_DATA DEVICE_DATA"],
        "redirect_uri": ["https://core.example/oauth/callback"], "state": [state],
    }
    completed = await oauth.complete(state=state, code="one-use-code", site_id=1234567, container_id="container-one")
    assert completed.site_id == 1234567
    assert completed.tokens.expires_at == NOW + dt.timedelta(hours=2)
    with pytest.raises(SolarEdgeAuthenticationError):
        await oauth.complete(state=state, code="replayed", site_id=1234567, container_id="container-one")
    await oauth.revoke("access")
    bodies = [__import__("json").loads(item.content) for item in requests]
    assert bodies[0]["grant_type"] == "authorization_code"
    assert bodies[1]["token"] == "access"
    assert requests[1].url.path == "/v2/oauth2/revoke-token"
    await http.aclose()


@pytest.mark.anyio
async def test_expired_or_unknown_oauth_state_fails_before_network() -> None:
    clock = FrozenClock(NOW)
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: pytest.fail("network called")))
    oauth = SolarEdgeOAuthClient(
        client_id="client", client_secret="secret", redirect_uri="https://core.example/oauth/callback",
        http_client=http, clock=clock,
    )
    _, state = oauth.begin(config_id="config", container_id="container")
    with pytest.raises(SolarEdgeAuthenticationError):
        await oauth.complete(state=state, code="code", site_id=1, container_id="other")
    _, state = oauth.begin(config_id="config", container_id="container")
    clock.advance(seconds=601)
    with pytest.raises(SolarEdgeAuthenticationError):
        await oauth.complete(state=state, code="code", site_id=1, container_id="container")
    await http.aclose()
