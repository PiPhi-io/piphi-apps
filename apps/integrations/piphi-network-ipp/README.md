# PiPhi IPP Printers

Python PiPhi **integration** for read-only monitoring of IPP Everywhere printers. It discovers `_ipp._tcp` and `_ipps._tcp` services or accepts a manual URI, then performs only `Get-Printer-Attributes`.

## v1 contract

- Stable identity requires `printer-uuid`; printers without one are rejected rather than assigned a host-derived identity.
- Reports printer state/reasons, marker level/color/type, supported counters, availability, and freshness.
- Keeps stale last-good state across outages and restarts; emits unavailable, recovered, and state-change transitions.
- Supports one read-only `refresh` command.
- Does **not** submit prints, inspect/manage jobs, administer printers, scan, fax, or downgrade configured IPPS.

See [`capability-catalog.json`](capability-catalog.json) for implemented, planned, and excluded surfaces and [`docs/provenance.md`](docs/provenance.md) for immutable research/scaffold evidence.

## Security

Targets must resolve exclusively to permitted private addresses. IPPS certificate verification is mandatory; a custom CA may be mounted below `/run/secrets`. Optional Basic credentials and persisted state use private storage and are recursively redacted from runtime output. All routes except `/health` require PiPhi runtime authentication and fail closed when no token is configured.

## Development

Requires Python 3.14 and PDM.

```sh
pdm install --check -G dev
pdm run python scripts/validate.py
pdm run pytest
npx --yes @piphi-network/cli@0.6.0 validate -C .
npx --yes @piphi-network/cli@0.6.0 inspect -C .
```

`publish-check` is also exercised. CLI issue [piphi_network_create#12](https://github.com/PiPhi-io/piphi_network_create/issues/12) tracks its incompatible nested-workflow and initial-version requirements for centralized monorepos. CLI provenance issue [#13](https://github.com/PiPhi-io/piphi_network_create/issues/13) tracks stale version output.

The container runs as UID/GID 10001 with all capabilities dropped and a read-only root filesystem; `/var/lib/piphi/ipp` is the only persistent writable volume.

Physical printer qualification is intentionally separate from deterministic CI qualification.
