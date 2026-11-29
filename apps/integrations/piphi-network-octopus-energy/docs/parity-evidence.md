# Home Assistant philosophy parity evidence

This is package-local engineering evidence, not Home Assistant certification,
Home Assistant inclusion, live-provider qualification, or a PiPhi quality-tier
promotion. The marketplace remains **draft**, **0% rollout**, **active**,
**unrated**, and qualification **unverified**.

The runtime adopts applicable behavioral ideas: validate before setup, reject a
duplicate tariff/region, preserve the old entry on failed reconfiguration,
remove runtime data cleanly, restore last-good state after restart, represent
rate values as measurements rather than cumulative energy, and test UTC/local
DST behavior. PiPhi-specific evidence adds fail-closed route authentication,
bounded concurrency, atomic persistence, and immutable container verification.

The supported provider boundary is only Octopus's public
`standard-unit-rates` endpoint for an explicitly configured matching GB
single-register electricity product and tariff code. No account, agreement,
billing, smart-meter, consumption, standing-charge, gas, export, multi-register,
or tariff-switching claim is made.

## Completed release ledger

| Gate | Immutable evidence | Result |
|---|---|---|
| Source review | [`piphi-apps#144`](https://github.com/PiPhi-io/piphi-apps/pull/144), merge `e9af6f19c6920fb7191003661a9126d085bad618` | merged |
| Source post-merge CI | [App CI `46217563060`](https://github.com/PiPhi-io/piphi-apps/actions/runs/46217563060), [monorepo `46217563031`](https://github.com/PiPhi-io/piphi-apps/actions/runs/46217563031) | passed |
| Namespaced release | [`apps/piphi-network-octopus-energy/v0.2.0`](https://github.com/PiPhi-io/piphi-apps/releases/tag/apps/piphi-network-octopus-energy/v0.2.0) | published |
| OCI index | `ghcr.io/piphi-io/piphi-network-octopus-energy@sha256:52422e330616c7ccbc1d10f21e406d54bbc31f9ebd18ff5d70eb78e9b27b16fe` | `linux/amd64`, `linux/arm64` |
| Release qualification | [workflow `46217573265`](https://github.com/PiPhi-io/piphi-apps/actions/runs/46217573265) | candidate and exact digest passed |
| Registry review | [`piphi-nework-registry#153`](https://github.com/PiPhi-io/piphi-nework-registry/pull/153), merge `8f4e8062d553ab5c504bac4e0ae752ede62595c6` | merged without governance promotion |
| Registry post-merge CI | [workflow `46218213698`](https://github.com/PiPhi-io/piphi-nework-registry/actions/runs/46218213698) | passed |

Release qualification used deterministic network-disabled API behavior and a
read-only root filesystem. It verified the healthcheck; non-root user; denied
unauthenticated operational, documentation, and schema routes; restart
restoration; OCI source/contract labels; per-platform SBOM and provenance
attestations; and the exact published index digest. No live account or meter was
used. The result is release evidence only: qualification remains `unverified`
until the independent governance workflow says otherwise.
