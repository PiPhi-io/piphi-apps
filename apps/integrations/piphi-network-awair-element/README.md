# Awair Element (Local API)

Read-only PiPhi integration for Awair Element devices with the local HTTP API enabled.

Windows executable development: [native pilot](docs/windows-native-pilot.md).
CI produces an unsigned EXE; the pilot guide also covers local test signing.
No Chief-installable release has been published and Windows is not yet qualified.

## Container state

New Core installs mount a named volume (key `piphi-network-awair-element-data`) at `/var/lib/piphi`
for the configuration snapshot and automation ledger. Core replacements retain
an existing bind at `/var/lib/piphi/awair-element` on the host. If it is
root-owned, stop the worker, back up the directory, and grant UID/GID
`10001:10001` write access to the directory and its state files before restart.
Switching to the named volume requires an explicit offline data migration.

Only authenticated Core configuration starts device polling. Mounted snapshots
alone cannot restore a device. Refresh receipts are scoped to the provisioned
container, device, configuration and request; older unbound receipts are ignored.

## Supported contract

- verified mDNS discovery for `AWAIR-ELEM-*` services
- stable device identity derived from the discovered or explicitly configured Awair identity
- latest air-quality readings from `GET /air-data/latest`
- bounded polling, stale-last-good state, recovery, removal, and startup config restoration
- an idempotent, read-only `refresh` command
- telemetry for only validated fields returned by the device

The runtime does **not** control the device, send notifications, infer missing readings, or claim that a device exists without mDNS plus a successful local API probe. Historical endpoints remain outside this release.

## Telemetry release order

This push change requires a **distinct Awair app release** through the normal
release workflow. Upgrade push installations before deploying Core's rejection
of `metrics.timestamp`. Do not reuse an existing artifact or override its version.

In push mode each poll sends health at runtime UTC. `available` and
`last_success_at` describe successful local reads. Measurements are sent
separately using the device's ISO timestamp (with `Z` or an explicit offset)
only when the observation is between zero and five minutes old. This limit
applies even when the configured poll interval is longer.

A reachable device with a missing, malformed, future, expired or out-of-order timestamp
remains available but reports `stale: true`. Refresh returns 503. Local state
retains only previously accepted measurements and their original timestamp,
if any. Cached `/state` reads also check age. A transport failure additionally
sets `available: false`. An equal, still-current observation can restore health
at its original device time. Aggregate refresh attempts every device and reports
a failed receipt if any read fails, while retaining the other devices' results.

## Security boundary

- only `/health` is public
- all other routes require `X-PiPhi-Integration-Token` matching `PIPHI_INTEGRATION_INTERNAL_TOKEN`
- provision `PIPHI_CONTAINER_ID` independently and send the same `X-Container-Id` on managed requests
- missing identity or token prevents discovery, restore, Core sync and protected route access
- device destinations must resolve exclusively to allowed local addresses
- requests are pinned to the validated address, ignore proxy environment variables, and reject redirects
- diagnostics omit configured addresses, mDNS names, payloads, and credentials
- the container runs as UID/GID `10001`, uses a digest-pinned base, hash-locked dependencies, and a non-writable application tree

`PIPHI_ALLOW_UNAUTHENTICATED` cannot bypass authentication. Native pull-only
workers also require a provisioned ID; their caller can omit the container header.
All supplied container and integration scopes must match the worker. When Core
sets `PIPHI_INTEGRATION_ID`, only that installed UUID matches, including on
startup restore. The manifest ID is a fallback only when the variable is absent.

## Development

```bash
pdm install -G dev
pdm run ruff check src tests
pdm run mypy src
pdm run pytest -q
pdm run bandit -q -r src
pdm run pip-audit --ignore-vuln PYSEC-2026-1845
```

`PYSEC-2026-1845` affects the dev-only pytest runner. The current Runtime TestKit requires pytest 8; the runtime image contains neither package. The exception can be removed when a TestKit release permits pytest 9.

The fake HTTP transport in `lib/awair_client.py` is deterministic and socket-free. It is a test fixture, not hardware evidence or runtime discovery.

## Qualification boundary

Software tests cover the runtime contract and failure behavior. Physical Awair Element qualification remains separate and must verify mDNS naming, Local API enablement, representative firmware payloads, and reconnect behavior on real hardware before any governance promotion. This workflow does not assess long-duration polling stability.

Use the [physical qualification record template](docs/hardware-qualification-template.md) with a real Awair Element. The companion wizard creates a private record and walks the operator through the required observations without fabricating or publishing evidence:

```bash
./scripts/run_hardware_qualification_wizard.sh
```

The wizard does not merge, publish, synchronize a registry, or authorize governance promotion. Review and redact the generated record before sharing it.
