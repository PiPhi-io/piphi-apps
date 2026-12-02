# PiPhi Network Waste Collection

Provider-independent, homeowner-maintained waste collection schedules.

Experimental Windows worker build and restricted pull-only mode:
[native development notes](docs/windows-native-pilot.md). This is unsigned
development work, not a published Windows/Chief-installable package.

## Scope

One configuration can contain up to 32 stable collection streams. Each stream
supports weekly, fortnightly or monthly recurrence, explicit one-off dates, and
skip or reschedule exceptions. Dates are evaluated as all-day calendar entries
in an IANA time zone. An exhausted schedule is marked stale and never receives
a fabricated future date.

This integration does **not** look up a municipality, scrape websites,
synchronize a provider, or import a calendar. `source_status=manual` means only
that validated local configuration was evaluated; it is not provider
confirmation.

## Configuration

```json
{
  "id": "home",
  "alias": "Home collections",
  "schedule_timezone": "Europe/London",
  "streams": [{
    "id": "refuse",
    "waste_type": "General waste",
    "recurrence": {
      "frequency": "weekly",
      "interval": 2,
      "start_date": "2027-01-04"
    },
    "dates": [],
    "exceptions": [{
      "date": "2027-12-27",
      "action": "reschedule",
      "replacement_date": "2027-12-28"
    }]
  }]
}
```

Keep each stream `id` stable. Renaming `waste_type` does not change entity
identity. Dates use `YYYY-MM-DD`; time zones use IANA database names.

## Development

```bash
pdm install -G dev --frozen-lockfile
pdm run pytest
pdm run ruff check src tests scripts
pdm run python scripts/validate.py
pdm run python scripts/check_release.py v0.2.0
```

Tests use controlled clocks, frozen synthetic fixtures with provenance, failure
injection, migration/restart scenarios, and property-based recurrence checks.
These are project gates, not Home Assistant certification or PiPhi
qualification claims.

## Container

```bash
docker build -t ghcr.io/piphi-io/piphi-network-waste-collection:0.2.0 .
docker run --rm --read-only --tmpfs /tmp --tmpfs /app/data \
  -e PIPHI_INTEGRATION_INTERNAL_TOKEN=change-me \
  -p 4205:4205 ghcr.io/piphi-io/piphi-network-waste-collection:0.2.0
```

Only `/health` is public. Other routes require
`X-PiPhi-Integration-Token`; an unset production token fails closed.
