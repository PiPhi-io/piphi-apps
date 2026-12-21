"""Executed only as an isolated qualification command, never packaged."""

from datetime import datetime, timedelta
from functools import partial

import httpx

from piphi_network_octopus_energy import main, state, tariffs


def respond(request: httpx.Request) -> httpx.Response:
    endpoint = ("https://api.octopus.energy/v1/products/AGILE-FLEX-22-11-25/"
                "electricity-tariffs/E-1R-AGILE-FLEX-22-11-25-A/standard-unit-rates/")
    if (request.method != "GET" or str(request.url.copy_with(query=None)) != endpoint
            or {"authorization", "cookie", "x-piphi-integration-token"} & set(request.headers)):
        raise AssertionError("unexpected public tariff request")
    instant = datetime.fromisoformat(request.url.params["period_from"]) + timedelta(hours=1)
    start = instant.replace(minute=instant.minute // 30 * 30, second=0, microsecond=0)
    step = timedelta(minutes=30)
    return httpx.Response(200, json={"next": None, "results": [
        {"valid_from": start.isoformat(), "valid_to": (start + step).isoformat(), "value_inc_vat": 12.5},
        {"valid_from": (start + step).isoformat(), "valid_to": (start + 2 * step).isoformat(), "value_inc_vat": 18.25},
    ]})


if __name__ == "__main__":
    # On restart even a poll racing the probe must not regenerate the saved prices.
    handler = respond
    if state._store().path.exists():
        handler = lambda _: httpx.Response(404)
    state.fetch_rates = partial(tariffs.fetch_rates, transport=httpx.MockTransport(handler))
    main.main()
