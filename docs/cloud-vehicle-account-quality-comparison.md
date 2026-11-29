# Cloud vehicle-account integration quality comparison

**Research cutoff:** 2026-11-16

**Repository revision audited:** [`e3eb2d3`](https://github.com/PiPhi-io/piphi-apps/tree/e3eb2d3084645ab2cf4f80e925368b28f6fdb27e)
**Scope:** `piphi-network-tesla-ev`, treated as a high-risk integration because an account token can expose precise location and vehicle state and, if command scopes are added, can affect physical access or vehicle operation.

## Executive verdict

| Package | Honest maturity slice | Release verdict |
|---|---|---|
| `piphi-network-tesla-ev` | A real, small Fleet API proof of concept: account vehicle listing, one-VIN status/data retrieval, and wake. It is **not** a production account integration: users paste an expiring access token, secrets and full VINs cross response surfaces, live `vehicle_data` has no budget/backoff policy, and sleep/staleness/error semantics are incomplete. | **Do not publish or enable for real accounts.** Block on P0 secret containment, OAuth lifecycle, endpoint trust, and request-budget work. After that, run a limited read-only pilot before reconsidering wake. |

Tesla has useful protocol code but unsafe lifecycle boundaries. No real-account or real-vehicle evidence exists in this repository.

## Method and source limits

This is a source audit, not a road test. Evidence was taken from the checked-out package, Tesla's owning Fleet API documentation, and current first-party Home Assistant Tesla Fleet code/docs at immutable revisions.

“Analogical IQS” below means an analogy to Home Assistant's Integration Quality Scale, not a Home Assistant certification or score. The reference Tesla integration itself still records open quality-scale items, including config-flow coverage, reconfiguration, stale devices, and test cleanup.[^ha-iqs]

## Evidence matrix

| Area | Package evidence | Owning/reference behavior | Finding |
|---|---|---|---|
| Authentication and token lifecycle | Config requires a raw `access_token`; there is no authorization-code flow, refresh token, expiry, scope inspection, revocation, or differentiated reauth.[^tesla-manifest][^tesla-app] | Tesla prescribes authorization code, `offline_access`, rotating single-use refresh tokens, and `login_required` handling.[^tesla-oauth] HA implements OAuth, account uniqueness, region selection, token refresh recovery, and reauth.[^ha-flow][^ha-coordinator] | **P0.** A pasted bearer is not an account lifecycle. |
| Secret containment | Discovery echoes the bearer in each device's `inputs`; registry entries retain the entire config; `/state` returns entries; diagnostic/event surfaces include full VINs. The manifest marks only `access_token` secret, not VIN/location.[^tesla-app][^tesla-manifest] | HA diagnostics explicitly redact IDs, VINs, tokens, and all location variants.[^ha-diagnostics] | **P0.** A bearer disclosure path is directly demonstrated. |
| Endpoint/region trust | Correct NA/EU/CN defaults are present, but user-editable `base_url` receives the bearer; invalid regions silently become NA; no 421 region recovery exists.[^tesla-client][^tesla-app] | HA derives region from the OAuth token, allows confirmation, and does not support China.[^ha-flow][^ha-docs] | Remove production URL overrides; resolve and validate region explicitly. |
| Vehicle identity and account shape | Discovery lists vehicles but does not paginate; each config duplicates account bearer and VIN. Runtime `deviceId` is the full VIN. No account-level unique ID, vehicle removal, or shared-driver privacy handling.[^tesla-client][^tesla-app] | Tesla list is paginated (default 100), and shared vehicles can hide private data.[^tesla-endpoints] HA keys the config entry to the OAuth subject and dynamically creates products, while acknowledging stale-device cleanup is unfinished.[^ha-flow][^ha-iqs] | Model an account hub with per-vehicle children and masked identifiers. |
| Polling, wake, cost, and limits | Refresh checks free summary then makes live `vehicle_data` only if online, which avoids an implicit wake. However, there is no scheduler, cache endpoint, Fleet Telemetry, configurable budget, 429/`Retry-After`, billing visibility, or concurrency control. Wake is exposed with two-attempt behavior metadata and no 10–60 s readiness loop.[^tesla-app][^tesla-behaviors] | Tesla says live `vehicle_data` should not be regularly polled, cached data never wakes the car but can be hours old, and Fleet Telemetry is preferred. Limits are 60 realtime-data, 3 wake, and 30 command requests/min/device/account; sub-500 responses are billable.[^tesla-endpoints][^tesla-billing] HA polls an awake vehicle every 10 minutes, backs off on rate-limit metadata, and pauses legacy vehicles to permit sleep.[^ha-docs][^ha-coordinator] | **P0 request-budget gap.** |
| State freshness and asleep/offline semantics | Summary state reports `online`, `asleep`, `offline`, or unknown, but detailed values become `null` whenever not online instead of preserving last-known values with source timestamps. `lastRefreshAt` is integration receipt time only. All refresh failures are flattened to strings; all action failures are labeled retryable.[^tesla-client][^tesla-app] | Tesla cached blocks carry timestamps and may be hours old.[^tesla-endpoints] HA preserves coordinator data on asleep/offline and rate limits and distinguishes recoverable expiry from `LoginRequired`.[^ha-coordinator] | Preserve last-known values, attach upstream timestamps/age, and represent reachability independently from value validity. |
| Commands and physical safety | Only refresh and wake exist; no signed driving/access command exists. Durable idempotency is positive. Wake is labeled medium risk but lacks per-vehicle cooldown, budget, confirmation, readiness polling, and error-specific retry policy.[^tesla-readme][^tesla-app][^tesla-tests] | Tesla requires Vehicle Command Protocol/virtual-key flows for relevant vehicles; HA installs a per-vehicle virtual key and signs commands.[^ha-docs] | Keep the package read-only until wake controls exist; design future commands deny-by-default. |
| Location and privacy | `include_location` defaults **true**. False suppresses emitted coordinates but still calls unrestricted `vehicle_data`; no proof shows data minimization at request time. Coordinates, speed, heading, shift state, VIN, and state can flow to telemetry/state/events; there is no retention/consent explanation.[^tesla-manifest][^tesla-client][^tesla-app] | Tesla supports location-specific scope/endpoints and shared-driver privacy; location retrieval can show an in-car sharing icon.[^tesla-endpoints] | Default location off; request it only after separate consent/scope; redact exact location/VIN everywhere; document retention and deletion. |
| Reauth/reconfigure | Posting config can replace values, but there is no guided OAuth reauth/reconfigure or account mismatch protection; expired token is a generic API error.[^tesla-app] | HA has reauth and refresh recovery; its reconfigure quality item remains open.[^ha-flow][^ha-iqs] | Add explicit reauth and safe reconfigure with account identity pinning. |
| Diagnostics and observability | `/diagnostics` emits active IDs and full configured VINs; events emit VIN and raw exception strings. No redaction tests, request/cost counters, rate-limit state, token health, or data age.[^tesla-app] | HA has explicit redaction lists and snapshot tests.[^ha-diagnostics][^ha-diagnostics-test] | Diagnostics must be useful without identifiers: hashed account/vehicle handles, region/adapter versions, age, categorized errors, and budget counters. |
| Tests, CI, releases, and field evidence | Mock HTTP/runtime tests cover normalization, invalid envelopes, location output filtering, command validation, and idempotency; no OAuth, 421/429/408, stale cache, secret redaction, scheduler, pagination, billing, or live tests. Runtime constant says `0.2.0` while package/manifest say `0.2.3`.[^tesla-tests][^tesla-app][^tesla-package] | Current HA pins an owning library and has broad component/config-flow/coordinator/diagnostic tests.[^ha-manifest][^ha-flow-test][^ha-diagnostics-test] | The portfolio entry uses `legacy-static` CI and skips container builds. No release qualification or real-account evidence is present.[^tesla-appmeta] |

## Package-by-package assessment

### `piphi-network-tesla-ev`

**What is genuinely good**

- Calls the official Fleet API rather than the legacy owner API, uses VIN-targeted routes, and separates summary from live data.
- Does not expose lock/unlock, remote start, climate, or charging commands without Vehicle Command Protocol support.
- Avoids calling live vehicle data when summary says the vehicle is not online.
- Supports output-level location suppression and durable command idempotency, and its mock tests cover those choices.

**Why it is still unsafe for real accounts**

1. **Bearer exfiltration is possible by design.** Discovery returns the bearer in its response, `/state` embeds registry entries containing config, and a user-editable URL override determines where the Authorization header is sent. These are release blockers, independent of route-level runtime authentication.
2. **The credential expires with no recovery.** There is no refresh token or consent flow, no account subject binding, no scope check, no revocation path, and no distinction between refreshable expiry and user-required reauth.
3. **Its “refresh” contract has no operating budget.** There is no periodic coordinator, but any UI/automation can trigger a billable live request. No rate-limit headers, 429 backoff, daily/monthly budget, cooldown, or shared-account contention is modeled.
4. **The state model erases knowledge.** A sleeping/offline read replaces detailed last-known values with nulls; a successful receipt timestamp is mistaken for upstream freshness; and raw errors are mixed into state. Automations cannot reliably distinguish “known old value,” “not supported,” “permission denied,” and “temporarily unreachable.”
5. **Privacy is opt-out and incomplete.** Location defaults on, while disabling it only filters downstream output. Full VINs are identifiers and should not be diagnostics/event labels. Speed/location/heading need a clear consent and retention boundary.

**Analogical IQS:** **Below Bronze / unrated.** Basic routes, tests, docs, idempotency, and entity naming exist, but the integration fails the spirit of safe config flow, test-before-configure, appropriate polling, secrets, reauth, diagnostics redaction, unavailable/stale semantics, and release evidence. It should not inherit quality from first-party HA Tesla Fleet.

## Cross-package safety and privacy invariants

These are release gates, not future polish:

1. **Owner consent and least privilege:** use vendor consent/OAuth where available; request read scopes before command scopes and location separately. Never ask users to surrender account passwords to PiPhi when an official delegated flow exists.
2. **Secret non-observability:** access/refresh tokens, passwords, PINs, API keys, cookies, authorization codes, and private keys must never appear in discovery, state, telemetry, entities, events, logs, diagnostics, exception strings, or idempotency records. Enforce with recursive redaction tests.
3. **Trusted destinations only:** bearer credentials may be sent only to an adapter-owned allowlist. Test/proxy URL overrides must be build- or environment-gated, never user-editable production config.
4. **Stable, private identity:** bind the config to vendor account subject plus immutable vendor vehicle ID; use an opaque internal device ID. VIN may be shown only where necessary and must be masked/redacted elsewhere. Detect account mismatch during reauth.
5. **Location is explicit opt-in:** default off; obtain separate consent and scope; minimize requested fields; honor vehicle/account privacy settings; never infer permission from prior cached data; document storage, retention, export, and deletion.
6. **Sleep and battery protection:** cached reads first; no implicit wake; per-vehicle wake/force-refresh cooldown and daily budget; never schedule wake to satisfy a freshness target. Explain cost and 12 V/traction-battery effects before enablement.
7. **Freshness is first-class:** every value carries source timestamp/age and quality. Keep last-known values while separately reporting online/asleep/offline/unavailable/auth-failed/rate-limited. “Configured” is not “connected”; receipt time is not vehicle observation time.
8. **Commands are deny-by-default:** expose only adapter- and vehicle-negotiated capabilities. Require explicit vehicle target, fresh safety preconditions, risk-appropriate confirmation, durable idempotency, serialization, bounded timeout, asynchronous status reconciliation, and no blind retry of physical mutations.
9. **Typed failure policy:** distinguish invalid credentials, refreshable expiry, consent/scope denial, wrong region, subscription/entitlement, vehicle asleep/offline, stale data, rate limit, billing suspension, command precondition, and vendor outage. Retry only proven transient/idempotent cases and obey server backoff.
10. **Account-level budgets and concurrency:** coordinate all configs sharing an account; record requests/wakes/commands and remaining/reset metadata; provide user-set limits below vendor limits; prevent simultaneous poll/command storms.
11. **Redacted supportability:** diagnostics contain adapter/region/version, capability negotiation, timestamps/age, categorized errors, and budget counters—but no precise location, routes, VIN, account IDs, tokens, or raw vendor payloads.
12. **Evidence before release:** mocked contract tests, sanitized representative vehicle fixtures, failure-injection tests, container CI, and a documented real-account/real-vehicle qualification matrix are mandatory. Live tests must be opt-in, rate-capped, read-only by default, and never expose credentials in CI.

## Prioritized work

### P0 — block publication and real-account use

**Tesla**

- Remove bearer/token/config echo from discovery, state, events, and diagnostics; mask VIN; add recursive redaction regression tests.
- Remove user-editable `base_url` or enforce an exact Tesla regional allowlist; add a separately gated test transport.
- Replace pasted access tokens with Tesla authorization-code OAuth, rotating refresh-token persistence, scope inspection, account-subject uniqueness, expiry recovery, `LoginRequired` reauth, revocation guidance, and account-mismatch protection.
- Introduce an account coordinator and request ledger: serialize account/vehicle work; obey 429 reset/retry headers; classify 401/403/408/421/429/billing errors; never mark all failures retryable.
- Disable wake in release builds until per-vehicle cooldown/budget, explicit confirmation, 10–60 s readiness polling, and no-blind-retry behavior are tested.
- Default location off and request location-specific data only when opted in; stop sending exact location/speed/heading through general telemetry without a documented retention policy.

### P1 — minimum credible private pilot

**Tesla**

- Model one account with dynamic vehicle children, pagination, removal/tombstones, shared-driver privacy, region discovery/recovery, and opaque IDs.
- Prefer Fleet Telemetry for ongoing data or cached data where acceptable; otherwise implement a documented awake-only interval and cost estimate comparable to HA's 10-minute policy.
- Preserve last-known values and upstream timestamps; expose freshness/quality/reachability separately; test asleep, offline, poor connectivity, cached 404/412, scope denial, and billing suspension.
- Add redacted diagnostics and tests for every sensitive key/location nesting; align runtime/package/manifest versions.

### P2 — production hardening and breadth

- Add sanitized fixture matrices for Tesla generations and shared access, contract/property tests, chaos tests, and long-running budget/sleep tests.
- Build OCI images in CI, scan dependencies/images, verify manifests against artifacts, sign releases, generate SBOM/provenance, and reconcile GHCR versus stale Docker Hub metadata.
- Publish support runbooks for consent changes, wrong region, subscription expiry, rate/billing suspension, vehicle inactivity, vendor outage, removal, token revocation, and privacy deletion.
- Add opt-in field telemetry for request counts, latency, categorized failures, and stale age—never raw vehicle data—and require a documented pilot sign-off before changing rollout from 0%.

## Verification performed

- The package validator was run at the audited revision and passed (`Tesla runtime contract files are valid`).
- Package tests could not be executed reliably in the supplied harness: the active PDM environment first failed on missing `piphi_runtime_testkit_python`; with plugin autoload disabled, collection failed on an inconsistent OpenTelemetry installation (`opentelemetry._logs.severity`). This is an environment failure, not evidence that tests pass or fail.
- No real Tesla account credentials, vehicles, live-test configuration, sanitized captures, qualification report, or field-test attestation were found. The only vehicle payloads observed are mocks/fixtures.

## Sources

[^tesla-client]: PiPhi Tesla client and normalization, immutable revision: [`tesla.py`](https://github.com/PiPhi-io/piphi-apps/blob/e3eb2d3084645ab2cf4f80e925368b28f6fdb27e/apps/integrations/piphi-network-tesla-ev/src/piphi_network_tesla_ev/tesla.py).
[^tesla-app]: PiPhi Tesla runtime, immutable revision: [`app.py`](https://github.com/PiPhi-io/piphi-apps/blob/e3eb2d3084645ab2cf4f80e925368b28f6fdb27e/apps/integrations/piphi-network-tesla-ev/src/piphi_network_tesla_ev/app.py).
[^tesla-manifest]: PiPhi Tesla manifest, immutable revision: [`src/manifest.json`](https://github.com/PiPhi-io/piphi-apps/blob/e3eb2d3084645ab2cf4f80e925368b28f6fdb27e/apps/integrations/piphi-network-tesla-ev/src/manifest.json).
[^tesla-readme]: PiPhi Tesla stated scope, immutable revision: [`README.md`](https://github.com/PiPhi-io/piphi-apps/blob/e3eb2d3084645ab2cf4f80e925368b28f6fdb27e/apps/integrations/piphi-network-tesla-ev/README.md).
[^tesla-behaviors]: PiPhi Tesla behavior retry/freshness/safety metadata, immutable revision: [`src/behaviors.json`](https://github.com/PiPhi-io/piphi-apps/blob/e3eb2d3084645ab2cf4f80e925368b28f6fdb27e/apps/integrations/piphi-network-tesla-ev/src/behaviors.json).
[^tesla-tests]: PiPhi Tesla mocked tests, immutable revision: [`tests_python/test_tesla.py`](https://github.com/PiPhi-io/piphi-apps/blob/e3eb2d3084645ab2cf4f80e925368b28f6fdb27e/apps/integrations/piphi-network-tesla-ev/tests_python/test_tesla.py).
[^tesla-package]: PiPhi Tesla package version/dependencies, immutable revision: [`pyproject.toml`](https://github.com/PiPhi-io/piphi-apps/blob/e3eb2d3084645ab2cf4f80e925368b28f6fdb27e/apps/integrations/piphi-network-tesla-ev/pyproject.toml).
[^tesla-appmeta]: PiPhi Tesla portfolio CI/release metadata, immutable revision: [`piphi-app.json`](https://github.com/PiPhi-io/piphi-apps/blob/e3eb2d3084645ab2cf4f80e925368b28f6fdb27e/apps/integrations/piphi-network-tesla-ev/piphi-app.json).
[^tesla-endpoints]: Tesla, [Vehicle Endpoints](https://developer.tesla.com/docs/fleet-api/endpoints/vehicle-endpoints) (live owning documentation, accessed by cutoff).
[^tesla-billing]: Tesla, [Billing and Limits](https://developer.tesla.com/docs/fleet-api/billing-and-limits) (live owning documentation, accessed by cutoff).
[^tesla-oauth]: Tesla, [Third-Party Tokens](https://developer.tesla.com/docs/fleet-api/authentication/third-party-tokens) (live owning documentation, accessed by cutoff).
[^ha-docs]: Home Assistant Tesla Fleet documentation at immutable revision [`b86ad88`](https://github.com/home-assistant/home-assistant.io/blob/b86ad8850f807f39580b5a6636967d96178f1214/source/_integrations/tesla_fleet.markdown).
[^ha-flow]: Home Assistant Tesla Fleet OAuth/config flow at immutable revision [`7682317`](https://github.com/home-assistant/core/blob/76823177f8d296dbbf017fe59627757b695e71d5/homeassistant/components/tesla_fleet/config_flow.py).
[^ha-coordinator]: Home Assistant Tesla Fleet polling, sleep, token, and rate-limit handling at immutable revision [`7682317`](https://github.com/home-assistant/core/blob/76823177f8d296dbbf017fe59627757b695e71d5/homeassistant/components/tesla_fleet/coordinator.py).
[^ha-diagnostics]: Home Assistant Tesla Fleet diagnostics redaction at immutable revision [`7682317`](https://github.com/home-assistant/core/blob/76823177f8d296dbbf017fe59627757b695e71d5/homeassistant/components/tesla_fleet/diagnostics.py).
[^ha-iqs]: Home Assistant Tesla Fleet quality-scale declaration at immutable revision [`7682317`](https://github.com/home-assistant/core/blob/76823177f8d296dbbf017fe59627757b695e71d5/homeassistant/components/tesla_fleet/quality_scale.yaml).
[^ha-manifest]: Home Assistant Tesla Fleet manifest/library pin at immutable revision [`7682317`](https://github.com/home-assistant/core/blob/76823177f8d296dbbf017fe59627757b695e71d5/homeassistant/components/tesla_fleet/manifest.json).
[^ha-flow-test]: Home Assistant Tesla Fleet config-flow tests at immutable revision [`7682317`](https://github.com/home-assistant/core/blob/76823177f8d296dbbf017fe59627757b695e71d5/tests/components/tesla_fleet/test_config_flow.py).
[^ha-diagnostics-test]: Home Assistant Tesla Fleet diagnostics tests/snapshot at immutable revision [`7682317`](https://github.com/home-assistant/core/blob/76823177f8d296dbbf017fe59627757b695e71d5/tests/components/tesla_fleet/test_diagnostics.py).
