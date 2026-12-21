"""HA-style lifecycle tests adapted to PiPhi's deliberately narrower surface.

The pattern sources are Home Assistant Core's Tesla Fleet config-flow, init,
diagnostics, and service tests at 76823177f8d296dbbf017fe59627757b695e71d5.
All provider traffic terminates at the HTTP-level fake Fleet transport.
"""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from piphi_network_tesla_ev.app import service
from fake_fleet import ACCOUNT_SUBJECT, VIN, FakeFleetTransport
from piphi_network_tesla_ev.tesla import TeslaAPIError


TOKEN = "tesla-runtime-test-token"
HEADERS = {"X-PiPhi-Integration-Token": TOKEN}


async def start_oauth(
    client: httpx.AsyncClient, **options: object
) -> tuple[str, str]:
    response = await client.post(
        "/oauth/start", headers=HEADERS, json={"region": "na", **options}
    )
    assert response.status_code == 200, response.text
    query = parse_qs(urlparse(response.json()["authorization_url"]).query)
    return query["state"][0], query["scope"][0]


async def oauth_session(
    client: httpx.AsyncClient, **options: object
) -> str:
    state, _ = await start_oauth(client, **options)
    response = await client.get(
        "/oauth/callback", params={"state": state, "code": "fixture-code"}
    )
    assert response.status_code == 200, response.text
    return response.json()["oauth_session"]


async def configure(
    client: httpx.AsyncClient,
    *,
    config_id: str = "account-1",
    oauth_options: dict[str, object] | None = None,
    **options: object,
) -> dict[str, object]:
    session = await oauth_session(client, **(oauth_options or {}))
    response = await client.post(
        "/config",
        headers=HEADERS,
        json={
            "id": config_id,
            "oauth_session": session,
            "region": "na",
            "include_location": False,
            "read_only": True,
            "enable_wake": False,
            **options,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def only_device(config_id: str = "account-1") -> str:
    return next(iter(service.configs[config_id]["vehicles"]))


@pytest.mark.anyio
async def test_oauth_scope_selection_matches_requested_features(
    client: httpx.AsyncClient,
) -> None:
    """Mirror HA's assertions that optional scopes follow enabled features."""
    _state, base_scope = await start_oauth(client)
    assert base_scope.split() == ["openid", "offline_access", "vehicle_device_data"]

    _state, expanded_scope = await start_oauth(
        client, include_location=True, enable_wake=True
    )
    assert expanded_scope.split() == [
        "openid",
        "offline_access",
        "vehicle_device_data",
        "vehicle_location",
        "vehicle_cmds",
    ]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "payload", "expected_status", "category"),
    [
        (401, {"error": "login_required"}, 401, "login_required"),
        (500, {"error": "temporary outage"}, 503, "oauth_vendor_unavailable"),
        (400, {"error": "invalid_grant"}, 503, "oauth_request_rejected"),
    ],
)
async def test_oauth_callback_failures_are_typed_and_state_is_single_use(
    _fake_transport: FakeFleetTransport,
    client: httpx.AsyncClient,
    status: int,
    payload: dict[str, str],
    expected_status: int,
    category: str,
) -> None:
    """Adapt HA's OAuth error matrix without leaking provider response bodies."""
    state, _ = await start_oauth(client)
    _fake_transport.inject("/oauth2/v3/token", status, payload)

    failed = await client.get(
        "/oauth/callback", params={"state": state, "code": "fixture-code"}
    )
    assert failed.status_code == expected_status
    assert failed.json()["error_category"] == category
    assert "temporary outage" not in failed.text
    assert "invalid_grant" not in failed.text

    replay = await client.get(
        "/oauth/callback", params={"state": state, "code": "fixture-code"}
    )
    assert replay.status_code == 503
    assert replay.json()["error_category"] == "invalid_or_expired_state"


@pytest.mark.anyio
async def test_initial_setup_failure_leaves_no_partial_entry(
    _fake_transport: FakeFleetTransport,
    client: httpx.AsyncClient,
) -> None:
    """Follow HA's setup-error tests and prove connect-before-save semantics."""
    session = await oauth_session(client)
    _fake_transport.inject("/api/1/vehicles", 500, {"error": "outage"})

    failed = await client.post(
        "/config",
        headers=HEADERS,
        json={"id": "account-1", "oauth_session": session},
    )
    assert failed.status_code == 500
    assert not service.configs
    assert service.credentials.load(service._account_ref(ACCOUNT_SUBJECT)) is None

    await configure(client)
    assert set(service.configs) == {"account-1"}


@pytest.mark.anyio
async def test_reauthentication_flow_updates_only_the_existing_account(
    client: httpx.AsyncClient,
) -> None:
    """Exercise the complete reauth flow as HA does, not only service internals."""
    await configure(client)
    account_ref = service.configs["account-1"]["account_ref"]
    state, _ = await start_oauth(
        client, reauth_config_id="account-1", include_location=True
    )
    callback = await client.get(
        "/oauth/callback", params={"state": state, "code": "fixture-code"}
    )
    response = await client.post(
        "/config",
        headers=HEADERS,
        json={
            "id": "ignored-new-id",
            "oauth_session": callback.json()["oauth_session"],
            "include_location": True,
        },
    )

    assert response.status_code == 200, response.text
    assert set(service.configs) == {"account-1"}
    assert service.configs["account-1"]["account_ref"] == account_ref
    assert service.configs["account-1"]["include_location"] is True


@pytest.mark.anyio
async def test_rate_limit_without_retry_after_is_not_sticky(
    _fake_transport: FakeFleetTransport,
    client: httpx.AsyncClient,
) -> None:
    """Mirror HA's no-After case: preserve state but try next scheduled refresh."""
    await configure(client)
    device = only_device()
    good = await service.refresh("account-1", device)
    _fake_transport.inject(f"/api/1/vehicles/{VIN}", 429, {"error": "limited"})

    with pytest.raises(TeslaAPIError, match="rate_limited"):
        await service.refresh("account-1", device)
    calls_after_failure = len(_fake_transport.requests)
    degraded = service.configs["account-1"]["vehicles"][device]
    assert degraded["batteryLevel"] == good["batteryLevel"]
    assert degraded["vehicleState"] == "rate_limited"

    recovered = await service.refresh("account-1", device)
    assert len(_fake_transport.requests) > calls_after_failure
    assert recovered["vehicleState"] == "asleep"
    assert recovered["errorCategory"] is None
    # The retry succeeded, but the provider still returned the original sample.
    assert recovered["dataQuality"] == "last_known" and recovered["stale"]
    assert recovered["observedAt"] is None and recovered["lastRefreshAt"] == good["lastRefreshAt"]
    _fake_transport.clock.advance(1)
    newer = await service.refresh("account-1", device)
    assert newer["dataQuality"] == "cached" and newer["stale"]
    assert newer["observedAt"] != good["observedAt"]


@pytest.mark.anyio
async def test_asleep_force_live_still_uses_cached_data_and_never_wakes(
    _fake_transport: FakeFleetTransport,
    client: httpx.AsyncClient,
) -> None:
    """Preserve HA's sleep-first principle even when a caller requests freshness."""
    await configure(client)
    await service.refresh("account-1", only_device(), force_live=True)
    paths = [request["path"] for request in _fake_transport.requests]
    assert f"/api/1/vehicles/{VIN}/vehicle_data_cached" in paths
    assert f"/api/1/vehicles/{VIN}/vehicle_data" not in paths
    assert f"/api/1/vehicles/{VIN}/wake_up" not in paths


@pytest.mark.anyio
async def test_diagnostics_are_redacted_and_keep_live_boundary_explicit(
    _fake_transport: FakeFleetTransport,
    client: httpx.AsyncClient,
) -> None:
    """Use HA's diagnostics snapshot idea with explicit secret/privacy canaries."""
    await configure(client)
    response = await client.get("/diagnostics", headers=HEADERS)
    assert response.status_code == 200
    rendered = json.dumps(response.json())
    assert ACCOUNT_SUBJECT not in rendered
    assert VIN not in rendered
    assert _fake_transport.valid_access_token not in rendered
    assert _fake_transport.valid_refresh_token not in rendered
    assert "fixture-secret" not in rendered
    assert response.json()["diagnostics"]["qualification"] == {
        "simulator": False,
        "live_account": False,
    }


@pytest.mark.anyio
async def test_invalid_command_target_fails_before_provider_request(
    _fake_transport: FakeFleetTransport,
    client: httpx.AsyncClient,
) -> None:
    """Adapt HA's unknown-device service test to PiPhi command targeting."""
    await configure(client)
    before = len(_fake_transport.requests)
    response = await client.post(
        "/command",
        headers={**HEADERS, "X-PiPhi-Idempotency-Key": "invalid-target"},
        json={
            "command": "refresh",
            "config_id": "account-1",
            "device_id": "attacker-selected-device",
            "params": {},
        },
    )
    assert response.status_code == 400
    assert len(_fake_transport.requests) == before


@pytest.mark.anyio
async def test_idempotent_wake_replay_never_sends_a_second_command(
    _fake_transport: FakeFleetTransport,
    client: httpx.AsyncClient,
) -> None:
    """Match HA's service-call assertions while enforcing PiPhi idempotency."""
    await configure(
        client,
        oauth_options={"enable_wake": True},
        read_only=False,
        enable_wake=True,
    )
    payload = {
        "command": "wake_up",
        "config_id": "account-1",
        "device_id": only_device(),
        "params": {"confirm_wake": True},
    }
    headers = {**HEADERS, "X-PiPhi-Idempotency-Key": "same-wake"}

    first = await client.post("/command", headers=headers, json=payload)
    second = await client.post("/command", headers=headers, json=payload)
    assert first.status_code == second.status_code == 200
    assert first.json()["replayed"] is False
    assert second.json()["replayed"] is True
    wake_calls = [
        request
        for request in _fake_transport.requests
        if request["path"] == f"/api/1/vehicles/{VIN}/wake_up"
    ]
    assert len(wake_calls) == 1


@pytest.mark.anyio
async def test_wake_auth_failure_is_not_blindly_retried(
    _fake_transport: FakeFleetTransport,
    client: httpx.AsyncClient,
) -> None:
    """A mutating command follows HA's fail-closed service pattern, without retry."""
    await configure(
        client,
        oauth_options={"enable_wake": True},
        read_only=False,
        enable_wake=True,
    )
    device = only_device()
    generation = _fake_transport.refresh_generation
    _fake_transport.inject(f"/api/1/vehicles/{VIN}/wake_up", 401, {"error": "expired"})

    response = await client.post(
        "/command",
        headers={**HEADERS, "X-PiPhi-Idempotency-Key": "failed-wake"},
        json={
            "command": "wake_up",
            "config_id": "account-1",
            "device_id": device,
            "params": {"confirm_wake": True},
        },
    )
    assert response.status_code == 401
    assert _fake_transport.refresh_generation == generation
    wake_calls = [
        request
        for request in _fake_transport.requests
        if request["path"] == f"/api/1/vehicles/{VIN}/wake_up"
    ]
    assert len(wake_calls) == 1
    assert service.configs["account-1"]["vehicles"][device]["lastAction"]["status"] == "failed"
