# PiPhi IPP Printers

Python PiPhi **integration** for read-only monitoring of IPP Everywhere printers. It discovers `_ipp._tcp` and `_ipps._tcp` services or accepts a manual URI, then performs only `Get-Printer-Attributes`.

## v1 contract

- Stable identity requires `printer-uuid`; printers without one are rejected rather than assigned a host-derived identity.
- Reports printer state/reasons, marker level/color/type, supported counters, availability, and freshness.
- Keeps stale last-good state across outages and restarts; emits unavailable, recovered, and state-change transitions.
- Supports one read-only `refresh` command.
- Does **not** submit prints, inspect/manage jobs, administer printers, scan, fax, or downgrade configured IPPS.

See [`capability-catalog.json`](capability-catalog.json) for implemented, planned, and excluded surfaces and [`docs/provenance.md`](docs/provenance.md) for immutable research/scaffold evidence.

## Software readiness

[`software-readiness.json`](software-readiness.json) is audited against the shared
[100-point rubric](../../../docs/software-readiness-rubric.md). Version `0.1.1`
has a package-local [exact-artifact evidence record](docs/software-readiness-0.1.1.json)
covering its immutable multi-architecture image, SBOM/provenance, restart and
authentication smoke, released CLI gates, and reviewed registry digest. The
100-point score is software evidence only and is not physical-printer qualification.

## Security

Targets must resolve exclusively to permitted private addresses. IPPS certificate verification is mandatory; a custom CA may be mounted below `/run/secrets`. Optional Basic credentials and persisted state use private storage and are recursively redacted from runtime output. Only `GET /health` is public. Operational requests require one `X-Container-Id` and one `X-PiPhi-Integration-Token` matching Core's `PIPHI_CONTAINER_ID` and `PIPHI_INTEGRATION_INTERNAL_TOKEN`. Unscoped or foreign saved printers are skipped on restart; reapply their configuration through Core.

## Development

Requires Python 3.14 and PDM.

```sh
pdm install --check -G dev
pdm run python scripts/validate.py
pdm run pytest
npx --yes @piphi-network/cli@0.6.1 validate -C .
npx --yes @piphi-network/cli@0.6.1 inspect -C .
npx --yes @piphi-network/cli@0.6.1 publish-check -C .
```

Release admission requires the published `@piphi-network/cli@0.6.1`; repository
checkouts and older package versions are not accepted as fallbacks.

The container runs as UID/GID 10001 with all capabilities dropped and a read-only root filesystem; `/var/lib/piphi/ipp` is the only persistent writable volume.

Physical printer qualification is intentionally separate from deterministic CI qualification.
