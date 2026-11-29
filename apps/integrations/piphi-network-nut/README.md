# PiPhi Network NUT

Read-only PiPhi integration for an existing Network UPS Tools `upsd`. One configured server can expose multiple UPS entities. This package does **not** install or access USB, serial, SNMP, or local NUT drivers and does not orchestrate shutdowns.

## Configuration

- `host`, `port` (default `3493`)
- optional least-privilege `username` and `password`; credentials require `tls_policy=required`
- `tls_policy`: `required` (default), `preferred` (anonymous legacy servers only), or `disabled`
- optional mounted `custom_ca_path`
- polling and stale thresholds

The endpoint must resolve only to local/private addresses. Its DNS answer is pinned for the active configuration, preventing public-address SSRF and DNS rebinding. Each connection has bounded I/O timeouts.

## Contract

The runtime lists UPSes and reads `LIST VAR` snapshots. It normalizes identity, status/alarms, battery charge/runtime, load, input/output voltage, and freshness. Missing values including `(null)` remain absent; malformed numeric values are omitted and diagnosed; unknown variables remain under `vendor_opaque`.

After a persisted baseline, it emits deduplicated `ups.on_battery`, `ups.utility_restored`, `ups.low_battery`, and `ups.low_battery_cleared` events. Failed polls preserve stale last-good state and use bounded exponential retry.

`POST /command` always returns `405`. `SET`, `INSTCMD`, `LOGIN`, `FSD`, outlet switching, arbitrary commands, and shutdown operations are excluded.

## Development

```bash
PDM_IGNORE_ACTIVE_VENV=1 pdm install -G dev
PDM_IGNORE_ACTIVE_VENV=1 pdm run pytest
npx --yes @piphi-network/cli@0.6.0 validate -C .
```

See [`capability-catalog.json`](capability-catalog.json), [`docs/provenance.md`](docs/provenance.md), and [`docs/contract.md`](docs/contract.md).

## Container

The image runs as UID/GID `65532`, supports a read-only root filesystem, and needs a writable `/data` volume only for last-good and transition-baseline persistence.
