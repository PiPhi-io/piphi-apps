# Waste Collection native worker development

**Unsigned Windows development worker, not a Chief-installable release.**
The ordinary Linux/container manifest, version and publication path are unchanged.
This source extension does not promote Windows catalog support or overwrite an
existing release. No physical device or provider account is needed: the actual
calendar engine evaluates explicitly entered local schedules.

## Restricted execution contract

`piphi_network_waste_collection.native.main` validates the host-assigned `PORT`
and requires `PIPHI_INTEGRATION_INTERNAL_TOKEN` before importing the runtime.
It refuses `PIPHI_ALLOW_UNAUTHENTICATED=true`, binds only `127.0.0.1`, and forces
`PIPHI_WASTE_NATIVE_PULL_ONLY=true`.

Only `/health` is public. All other available paths require
`X-PiPhi-Integration-Token`. Native mode never accepts the development auth
bypass, even if the normal FastAPI factory is used with the native flag.

Native paths:

- `GET /health`, `/contract`, `/entities`, `/state`, `/diagnostics`, `/ui-config`.
- `POST /config`, `/deconfigure`.

Commands, event ingress/egress, discovery, config sync, telemetry and API docs
are unavailable in this slice. Entity metadata does not advertise disabled
actions or action widgets. Each native state read re-evaluates local calendar
data, so midnight/day changes do not wait for the background poll.

Chief's per-launch token is inbound-only. Native startup does not enter the
Runtime Kit bootstrap/lifespan, synchronize Core configuration or schedule
outbound telemetry. Applying a config does not convert Chief's token into
outbound Core authority.

## State and truthfulness

Default state root: `%LOCALAPPDATA%/PiPhi/waste-collection`. A multi-instance
host must supply distinct protected paths:

- `PIPHI_SCHEDULE_DB_PATH`
- `PIPHI_AUTOMATION_LEDGER_PATH`
- `PIPHI_CONFIG_SNAPSHOT_PATH`

User-entered schedules remain persisted, but this restricted launch does not
automatically activate them on restart. Core/host must explicitly reapply the
desired configuration. Authenticated deconfiguration removes the selected stored
schedule even when it has not been reapplied after restart; other saved schedules
remain untouched.
Do not put writable state inside an immutable artifact payload.

Stream identity is configuration ID plus stable stream ID; renaming the display
label does not replace an entity. Native reads use the existing real calendar
engine and bundled IANA timezone data. Invalid config leaves the prior active
schedule intact. Exhausted schedules remain stale with no invented future date.

`source_status=manual` means evaluated local input, **not provider confirmation**.
`connected` refers to the configured local schedule runtime, not contact with
a municipality. Synthetic qualification schedules are test input, not claimed
household or provider data.

## Build

Use a disposable Windows Python 3.12 environment with app dependencies, developer
test dependencies and `PyInstaller==6.20.0`. The initial qualification environment
is not a locked release environment or a complete dependency SBOM.

```text
python scripts/build_native.py --output <private-build-directory>
```

Output:

- `waste-collection-native-pilot-unsigned.exe`
- `native-build-info.json`: EXE digest, source input hashes and installed build
  environment versions. The build fails if its source inputs change in flight.

No source binaries, certificates or credentials belong in Git. This command
does not sign, publish or install anything. Do not weaken Chief signature
verification to activate this development executable.

## Qualification boundaries

Core's `scripts/test-native-waste.py` runs the existing app tests and added native
tests with disposable state and no inherited credentials. The native tests cover
required token/port validation, absent/wrong auth, bypass refusal, disabled routes,
no SDK bootstrap/telemetry/auth-sync, timezone handling, stable identities, invalid
reconfiguration, explicit restart reapply and day rollover.

Core's `scripts/qualify-native-waste.py` uses the real EXE, Chief Windows worker
manager/Job containment, rotating per-launch credentials and constrained virtual
HTTP dispatcher. The catalog declaration is supplied by the **test fixture**:
this is not signed artifact admission, a real Core WebSocket session or the full
Core UI/database/history journey. A loopback Core fixture counts unexpected
requests; schedule payloads are explicitly synthetic.

Remaining milestones:

1. Reviewed signed artifact-set packaging/admission, without modifying old assets
   or using a development certificate as production publisher trust.
2. Core-owned calendar configuration/onboarding, owner/entity mapping and normal
   dashboard/history flow; do not route it through Awair's fixed sensor collector.
3. Supported lifecycle/update/state-migration boundaries and distribution
   qualification before making an end-user Windows support claim.

Physical device testing is not applicable to this manual-calendar integration.
It is not being replaced with simulated physical readings.
