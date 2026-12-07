from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from piphi_network_octopus_energy import state
from piphi_network_octopus_energy.persistence import RuntimeStore
from piphi_network_octopus_energy.schemas import DeviceConfig
from piphi_network_octopus_energy.tariffs import TariffRates, fetch_rates, parse_rates

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 9, 19, 12, 15, tzinfo=UTC)
PRODUCT = "AGILE-FLEX-22-11-25"
TARIFF = "E-1R-AGILE-FLEX-22-11-25-A"


def row(start: datetime | str, end: datetime | str, price: float, method: str | None = None) -> dict:
    return {
        "valid_from": start if isinstance(start, str) else start.isoformat(),
        "valid_to": end if isinstance(end, str) else end.isoformat(),
        "value_inc_vat": price,
        "payment_method": method,
    }


def rates(current: float = 12.5, upcoming: float | None = 18.25) -> TariffRates:
    return TariffRates(
        current,
        upcoming,
        "2026-09-19T12:30:00+00:00",
        "2026-09-19T12:00:00+00:00",
        "2026-09-19T12:30:00+00:00" if upcoming is not None else None,
        "2026-09-19T13:00:00+00:00" if upcoming is not None else None,
        NOW.isoformat(),
    )


def config(identifier: str = "tariff-a", **updates) -> DeviceConfig:
    return DeviceConfig(id=identifier, product_code=PRODUCT, tariff_code=TARIFF, **updates)


def test_frozen_public_fixture_has_authoritative_provenance_and_no_private_scope() -> None:
    fixture = json.loads((ROOT / "tests/fixtures/public-unit-rates.json").read_text())
    provenance = fixture["provenance"]
    assert provenance["authority"] == "Octopus Energy public REST API"
    assert provenance["documentation"].startswith("https://developer.octopus.energy/")
    assert provenance["contains_account_or_meter_data"] is False
    assert provenance["contains_real_credentials"] is False
    parsed = parse_rates(fixture, now=datetime.fromisoformat(fixture["query_instant"]))
    assert parsed.current_p_kwh == 12.5
    assert parsed.next_p_kwh == 18.25


def test_utc_local_and_dst_fold_instants_select_the_same_interval() -> None:
    fixture = json.loads((ROOT / "tests/fixtures/public-unit-rates.json").read_text())
    utc_now = datetime.fromisoformat(fixture["query_instant"])
    local_now = utc_now.astimezone(ZoneInfo("Europe/London"))
    assert local_now.fold == 1
    assert parse_rates(fixture, now=utc_now) == parse_rates(fixture, now=local_now)


def test_interval_boundaries_are_half_open_and_never_fabricate_next() -> None:
    payload = {"results": [row("2026-09-19T12:00Z", "2026-09-19T12:30Z", -2.5)]}
    selected = parse_rates(payload, now=NOW)
    assert selected.current_p_kwh == -2.5
    assert selected.next_p_kwh is None
    with pytest.raises(ValueError, match="current"):
        parse_rates(payload, now=datetime(2026, 9, 19, 12, 30, tzinfo=UTC))


@pytest.mark.parametrize(
    "rows, message",
    [
        ([row("2026-09-19T12:00Z", "2026-09-19T12:30Z", 1), row("2026-09-19T12:20Z", "2026-09-19T12:50Z", 2)], "Overlapping"),
        ([row("2026-09-19T12:00Z", "2026-09-19T12:30Z", 1), row("2026-09-19T12:45Z", "2026-09-19T13:15Z", 2)], "Gap"),
        ([row("2026-09-19T12:30Z", "2026-09-19T12:00Z", 1)], "Malformed"),
        ([{"valid_from": "bad", "valid_to": "bad", "value_inc_vat": "secret"}], "Malformed"),
    ],
)
def test_malformed_overlapping_and_gapped_intervals_fail_closed(rows, message) -> None:
    with pytest.raises(ValueError, match=message):
        parse_rates({"results": rows}, now=NOW)


@given(
    prices=st.lists(
        st.floats(min_value=-100, max_value=500, allow_nan=False, allow_infinity=False),
        min_size=2,
        max_size=20,
    )
)
def test_contiguous_interval_selection_is_order_and_exact_duplicate_invariant(prices) -> None:
    start = NOW.replace(minute=0)
    rows = [row(start + timedelta(minutes=30 * index), start + timedelta(minutes=30 * (index + 1)), price) for index, price in enumerate(prices)]
    duplicated_reversed = list(reversed(rows + rows))
    selected = parse_rates({"results": duplicated_reversed}, now=NOW)
    assert selected.current_p_kwh == prices[0]
    assert selected.next_p_kwh == prices[1]


def test_conflicting_duplicate_interval_fails_closed() -> None:
    interval = ("2026-09-19T12:00Z", "2026-09-19T12:30Z")
    with pytest.raises(ValueError, match="Conflicting duplicate"):
        parse_rates({"results": [row(*interval, 1), row(*interval, 2)]}, now=NOW)


@pytest.mark.anyio
async def test_fetch_is_network_disabled_fixed_origin_bounded_and_paginated() -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        current = row("2026-09-19T12:00Z", "2026-09-19T12:30Z", 18.4)
        upcoming = row("2026-09-19T12:30Z", "2026-09-19T13:00Z", 19.4)
        if "page=2" not in str(request.url):
            return httpx.Response(200, json={"results": [current], "next": str(request.url.copy_add_param("page", "2"))})
        return httpx.Response(200, json={"results": [upcoming], "next": None})

    selected = await fetch_rates(PRODUCT, TARIFF, now=NOW, transport=httpx.MockTransport(respond))
    assert (selected.current_p_kwh, selected.next_p_kwh) == (18.4, 19.4)
    assert len(seen) == 2
    assert all(request.url.host == "api.octopus.energy" for request in seen)
    assert seen[0].url.params["page_size"] == "100"


@pytest.mark.anyio
@pytest.mark.parametrize("status", [429, 500, 503])
async def test_transient_statuses_retry_with_controlled_clock(status: int) -> None:
    calls = 0
    delays: list[float] = []

    def respond(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            return httpx.Response(status, headers={"Retry-After": "1"})
        return httpx.Response(200, json={"results": [row("2026-09-19T12:00Z", "2026-09-19T12:30Z", 1)]})

    async def sleep(delay: float) -> None:
        delays.append(delay)

    await fetch_rates(PRODUCT, TARIFF, now=NOW, transport=httpx.MockTransport(respond), sleep=sleep)
    assert calls == 3
    assert delays == [1.0, 1.0]


@pytest.mark.anyio
async def test_404_is_not_retried_and_unsafe_or_excess_pagination_is_rejected() -> None:
    calls = 0

    def missing(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(404)

    with pytest.raises(httpx.HTTPStatusError):
        await fetch_rates(PRODUCT, TARIFF, now=NOW, transport=httpx.MockTransport(missing))
    assert calls == 1

    def unsafe(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [], "next": "https://example.invalid/steal"})

    with pytest.raises(ValueError, match="Unsafe"):
        await fetch_rates(PRODUCT, TARIFF, now=NOW, transport=httpx.MockTransport(unsafe))


def test_setup_rejects_accounts_gas_export_multi_register_and_mismatched_region_codes() -> None:
    assert config().tariff_code == TARIFF
    for field in ("api_key", "account_id", "meter_mpan", "standing_charge", "gas", "export", "registers"):
        with pytest.raises(ValueError, match="does not accept"):
            DeviceConfig(id="bad", product_code=PRODUCT, tariff_code=TARIFF, **{field: "canary"})
    with pytest.raises(ValueError, match="single-register"):
        DeviceConfig(id="bad", product_code=PRODUCT, tariff_code=f"E-2R-{PRODUCT}-A")
    with pytest.raises(ValueError, match="matching"):
        DeviceConfig(id="bad", product_code=PRODUCT, tariff_code="E-1R-OTHER-PRODUCT-A")


@pytest.mark.anyio
async def test_duplicate_tariff_region_and_failed_reconfigure_are_transactional(monkeypatch) -> None:
    async def successful(*_args, **_kwargs):
        return rates()

    monkeypatch.setattr(state, "fetch_rates", successful)
    await state.apply_config(config("first", alias="Original"))
    with pytest.raises(Exception, match="already configured"):
        await state.apply_config(config("duplicate"))

    async def failed(*_args, **_kwargs):
        raise httpx.ConnectError("injected failure")

    monkeypatch.setattr(state, "fetch_rates", failed)
    with pytest.raises(Exception, match="validation failed"):
        await state.apply_config(config("first", alias="Replacement"))
    assert state.registry.get("first")["alias"] == "Original"
    assert state._state_for("first")["current_rate"] == 12.5


@pytest.mark.anyio
async def test_last_good_stale_age_removal_and_restart_restoration(monkeypatch, tmp_path) -> None:
    clock = [NOW]
    monkeypatch.setattr(state, "UTC_NOW", lambda: clock[0])

    async def successful(*_args, **_kwargs):
        return rates()

    monkeypatch.setattr(state, "fetch_rates", successful)
    await state.apply_config(config("persisted"))
    clock[0] += timedelta(seconds=90)

    async def failed(*_args, **_kwargs):
        raise ValueError("provider body canary")

    monkeypatch.setattr(state, "fetch_rates", failed)
    stale = await state.refresh_entry(state.registry.get("persisted"))
    assert stale["current_rate"] == 12.5
    assert stale["stale_age_seconds"] == 90
    assert stale["data_stale"] is True
    assert "canary" not in json.dumps(stale)

    state.registry.remove("persisted")
    assert state.restore_persisted_state() == 1
    restored = state._state_for("persisted")
    assert restored["current_rate"] == 12.5
    assert restored["reason"] == "restored_last_good"
    assert await state.remove_config("persisted") is True
    assert RuntimeStore(tmp_path / "private" / "runtime.json").load()["entries"] == {}


def test_canonical_units_are_measurements_not_cumulative_statistics() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text())
    for capability in ("current_rate", "next_rate"):
        definition = manifest["capabilities"][capability]
        assert definition["unit"] == "p/kWh"
        assert definition["state_class"] == "measurement"
        assert definition.get("last_reset") is None


@pytest.mark.anyio
async def test_failed_refresh_respects_poll_interval_and_recovers(monkeypatch) -> None:
    monkeypatch.setattr(state, "_persist", lambda: None)

    async def successful(*_args, **_kwargs):
        return rates()

    monkeypatch.setattr(state, "fetch_rates", successful)
    await state.apply_config(config(poll_interval_seconds=300))
    entry = state.registry.get("tariff-a")
    entry["next_poll_at"] = 0
    monkeypatch.setattr(state.time, "monotonic", lambda: 1000)

    async def failed(*_args, **_kwargs):
        raise httpx.ConnectError("fixture outage")

    monkeypatch.setattr(state, "fetch_rates", failed)
    stale = await state.refresh_entry(entry)
    assert stale["current_rate"] == 12.5
    assert stale["data_stale"] is True
    assert entry["next_poll_at"] == 1300

    monkeypatch.setattr(state, "fetch_rates", successful)
    recovered = await state.refresh_entry(entry)
    assert recovered["connected"] is True
    assert recovered["data_stale"] is False
    assert "reason" not in recovered


@pytest.mark.anyio
@pytest.mark.parametrize("removed", [False, True])
@pytest.mark.parametrize("failed", [False, True])
async def test_obsolete_refresh_cannot_publish_after_config_change(
    monkeypatch, removed, failed
) -> None:
    persisted = []
    delivered = []
    monkeypatch.setattr(state, "_persist", lambda: persisted.append(True))
    monkeypatch.setattr(
        state, "_schedule_telemetry", lambda *args: delivered.append(args)
    )

    async def successful(*_args, **_kwargs):
        return rates()

    monkeypatch.setattr(state, "fetch_rates", successful)
    await state.apply_config(config())
    original = state.registry.get("tariff-a")
    started = asyncio.Event()
    finish = asyncio.Event()

    async def delayed(*_args, **_kwargs):
        started.set()
        await finish.wait()
        if failed:
            raise httpx.ConnectError("fixture outage")
        return rates(current=99)

    monkeypatch.setattr(state, "fetch_rates", delayed)
    refresh = asyncio.create_task(state.refresh_entry(original))
    await started.wait()
    if removed:
        await state.remove_config("tariff-a")
    else:
        monkeypatch.setattr(state, "fetch_rates", successful)
        await state.apply_config(
            DeviceConfig(
                id="tariff-a",
                product_code=PRODUCT,
                tariff_code="E-1R-AGILE-FLEX-22-11-25-B",
            )
        )
    before = len(persisted), len(delivered)
    finish.set()
    outcome = await refresh
    assert outcome["connected"] is False
    assert (len(persisted), len(delivered)) == before
    if removed:
        assert "tariff-a" not in state.registry.state_snapshots
    else:
        assert state._state_for("tariff-a")["current_rate"] == 12.5
        assert state._state_for("tariff-a")["connected"] is True
