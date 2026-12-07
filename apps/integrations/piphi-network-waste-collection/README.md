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
docker run -d --name waste-collection --read-only --tmpfs /tmp \
  --mount type=volume,source=waste-collection-data,target=/app/data \
  --env-file .env \
  -p 127.0.0.1:4205:4205 ghcr.io/piphi-io/piphi-network-waste-collection:0.2.0
```

Create a private `.env` from `.env.example` and set a strong unique
`PIPHI_INTEGRATION_INTERNAL_TOKEN` before starting. Do not commit it. The named
volume retains schedules across container replacement; a tmpfs at `/app/data`
is suitable only for disposable tests. The image runs as UID/GID 65532; any
alternative bind-mounted state directory must be writable by that identity.

Only `/health` is public. Other routes require
`X-PiPhi-Integration-Token`; an unset production token fails closed.
Use authenticated `POST /config` with the JSON above, then `GET /entities` and
`GET /state` to inspect the evaluated manual calendar. `GET /health` checks the
process, not municipality/provider connectivity. Docker mode restores saved
schedules at startup; native pull-only mode instead requires explicit reapply.
Authenticated `POST /deconfigure` with `{"config_id":"home"}` deletes only that
saved schedule, including one that is inactive after a native restart.

Use `docker stop --time 30 waste-collection` for graceful shutdown and
`docker start waste-collection` to restart with the same state. Removing the
container does not remove the named volume. This example exposes HTTP only on
host loopback; a separate Core container requires an explicitly reviewed private
network configuration rather than a public host port.
