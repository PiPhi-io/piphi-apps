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
npx --yes @piphi-network/cli@0.6.1 validate -C .
```

See [`capability-catalog.json`](capability-catalog.json), [`docs/provenance.md`](docs/provenance.md), and [`docs/contract.md`](docs/contract.md).

The deterministic fake-`upsd` suite covers `usbhid-ups`, `apcsmart`,
`nutdrv_qx`/Blazer, `snmp-ups`, and minimal NUT 1.1-shaped responses. These are
protocol fixtures, not physical model or firmware certification. Package-local
quality evidence is recorded in [`quality-score.json`](quality-score.json); the
marketplace quality tier remains `unrated` and qualification remains
`unverified`.

## Failure and recovery

The last good reading remains available until `stale_after_seconds` expires.
During an outage the server and each UPS are disconnected, then become stale/unavailable at
that threshold. Retained UPS values keep their original freshness timestamp.
Socket cleanup is timeout-bounded, including a stalled TLS shutdown, and a peer
reset during close does not replace the read outcome.
Polling uses bounded exponential backoff and automatically
returns to the configured cadence after recovery. Removed UPS names are purged
from last-good state and establish a fresh transition baseline if they later
return. Reconfiguration tests the replacement connection before swapping out the
active poller, and concurrent reconfigurations for one server are serialized.

Transition baselines and last-good values are atomically persisted under
`/data`. Corrupt or non-UTF-8 persistence is ignored safely. Deconfiguration
stops the poller and removes that configuration's persisted state.

Native Windows uses `PIPHI_NUT_STATE_PATH` (default `./data/nut-state.json`).
Its immediate directory and files are created with a protected DACL granting
only the current process owner full control, before writing any state. Existing
directories/files must already match that owner-private ACL; inherited/shared
ACLs are rejected, not repaired or silently adopted. Use a new dedicated state
directory beneath an existing local base directory. Missing higher ancestors
are not implicitly created. Reparse points (including ancestor junctions),
hard-linked files, alternate streams and normalized path aliases are rejected.
Do not point the app at a legacy/shared state directory: back up any required
state and have its operator provision an explicitly owner-private location.
POSIX writes retain mode `0600`, with newly created state directories `0700`.

Windows tests query actual owner/DACL privacy and exercise replacement/restart;
they do not substitute POSIX mode bits for ACL checks. Linux CI uses
`pytest --cov-config=coverage-posix.ini` to omit only the Win32 adapter from its
coverage denominator. Default Windows tests measure that adapter too; the
coverage gate remains 90%.

## Troubleshooting and removal

- `authentication`: verify the least-privilege NUT username/password and the
  server's ACL; credentials are never sent without verified STARTTLS.
- `connection`: verify private DNS/IP routing, port `3493`, STARTTLS support, and
  the mounted CA path. DNS answers may not change while configured.
- `stale`: the last successful values are retained but explicitly marked stale;
  recovery is automatic when `upsd` returns.
- To remove the integration, deconfigure it in PiPhi Core. This stops polling
  and deletes its persisted transition baseline; it does not modify NUT or the
  UPS.

## Container

The image runs as UID/GID `65532`, supports a read-only root filesystem, and needs a writable `/data` volume only for last-good and transition-baseline persistence.
