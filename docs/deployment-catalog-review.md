# Runtime choices across the app catalog

The review now covers **all 47 integrations and 11 platform services**, not
just rtl_433. Ten widget packages are excluded because they are not independent
integration/service execution backends.

- [Per-package assessments and source links](deployment-review.md)
- [Machine-readable report](deployment-review.json)
- [Explicit review decisions](deployment-decisions.json)
- [Pinned source baseline and input digests](deployment-baseline.json)
- [Per-OS preference corrections](backend-preferences.json)
- [Upstream research, trade-offs and limitations](backend-research.md)
- [Per-package citation/evidence ledger](backend-research.json)

## Per-OS preference correction

The earlier rollout preserved legacy behavior and chose Docker for every
`either` package. That was a conservative packaging default, **not a per-OS
assessment**, and should not remain the preferred desktop backend by accident.
The explicit correction policy reviews all 58 packages against Apps source
`5123f3466c88d467157effd49c7efc6f2f0c4894`.

Every `deployment_review` now includes `platform_preferences` for Linux,
Windows and macOS, a pinned `preference_source_revision` and a package-specific
`preference_reason`. These fields are advisory only. The older `recommendation`
describes the broad packaging class; it is not the authoritative OS preference.
Backend recommendation and current implementation are separate questions.
Every package now has an architectural target on every OS, including unfinished
packages. `platform_plans` records the approach, implementation status and
remaining work for all 58 packages. None of those plans changes
runtime eligibility or removes an implementation block.

- **34 existing Windows candidate preferences change Docker → native.**
  These are host-network/cloud/gateway consumers and independent parents, not
  copies of their companion services. Their backend statuses and every
  prerequisite are unchanged; they still cannot execute as qualified packages.
- **Research revises full-stack desktop defaults:** Mosquitto, Zigbee2MQTT,
  rtl_433 and go2rtc have upstream native paths; their wrappers alone still do
  not supply those binaries, dependencies or durable state. Wyze remains Docker;
  Matter's Windows plan requires a separately qualified Linux VM/host, while
  macOS targets native investigation. See the research ledger for OS limits.
- **Nine legacy proxy packages keep their actual runtime paths.** Advisory
  desktop preference does not relabel `proxy` as native, install Docker, or
  shadow legacy behavior with a new `deployment_options` object. In particular,
  Zigbee's Python parent and Zigbee2MQTT both target native desktops, but
  independently: neither recommendation migrates their legacy runtime.
  The legacy migration remains explicit follow-up work.
- **Four hardware-deferred execution declarations remain Linux-only.** GPS,
  Modbus RTU and Z-Wave JS have host-serial desktop preferences but no newly
  enabled backend. Atmotube now has a native desktop BLE implementation plan,
  including Windows backend and CoreBluetooth UUID/consent work.
- **Four missing implementations stay blocked but have architecture plans.**
  Dyson targets the Linux container and shared native desktop network client.
  I2C/SPI target native exact-adapter ownership on all OSes: Linux bus nodes or
  explicitly selected desktop USB bridges, not assumed Mac/PC internal buses.
  LLM Vision targets a portable containerized broker on all OSes, with optional
  native model engines kept independent. Its consent/provider/queue/retention
  implementation remains required before quarantine can be lifted.
- **macOS choices are source-level planning only:** no macOS execution options,
  artifact declarations or compatibility claims are introduced. Bleak's generic
  backend path is not proof of macOS permissions, passive scanning or hardware
  behavior.

Architectural counts: Linux 50 Docker / eight native; Windows 55 native /
three Docker; macOS 56 native / two Docker. LLM Vision's container recommendation
is a planned broker, not a newly implemented service. I2C/SPI's future Linux native preference
does not replace their current mock-only package behavior. Ten widgets remain
separate UI artifacts, not independent native/Docker runtimes.

`scripts/review_deployments.py --refresh-preferences` regenerates only known
old/new metadata values from the explicit policy. It fails on unfamiliar edits.
The preservation guard permits only a preference within an already declared
platform/backend set, never platform/backend addition, requirement removal,
status promotion or edits to runtime, dependency, version or artifact fields.
When an architectural target is undeclared (including native Windows rtl_433),
it remains advisory and the operational preference is retained. No backend is
added just to make the recommendation executable.
The original baseline is retained; even the pre-existing 433 MHz execution
options permit only the reviewed preference delta.

```bash
python -m unittest discover -s tests -p 'test_*.py'
python scripts/review_deployments.py
python scripts/validate_monorepo.py
```

Every one of the 58 manifests now contains `deployment_review`: recommendation,
planned Windows backends, prerequisites, source assessment and an explicit
`source-review-only` evidence label. This is **advisory metadata**, not an
execution grant; Core must not launch from it. Execution selection uses the
separate, already shared `deployment_options` contract.

## Original rollout (historical)

Runtime recommendations: four native-preferred, six Docker-preferred, 39 either,
five hardware-dependent and four implementation-blocked.

Deployment actions:

- **41 candidate-option packages:** Core-readable native/Docker Windows
  candidates with explicit prerequisites. The two previously changed rtl_433
   packages originally kept their execution options unchanged. The later
   preference-only correction above changes the 433 MHz parent's Windows
   preference, not the bridge or any eligibility requirement.
- **Four hardware-deferred packages:** preserve the existing Linux Docker
  declaration but do not invent a preferred Windows driver/adapter. Their
  execution options contain Linux only until hardware/backend selection.
- **Nine existing proxy packages:** retain existing Windows/macOS runtime
  declarations and the legacy execution path. Adding a new candidate-only
  `deployment_options` object would shadow those declarations and disable them.
  Review findings are recorded, but execution migration is deferred.
- **Four implementation-blocked packages:** preserve scaffold/mock/quarantine
  restrictions. No new backend eligibility is added.

There are now 45 `deployment_options` objects, **43 newly added**. All newly
listed Windows choices are candidates, never supported. The initial “either”
preference kept the packaged OCI approach. That default is superseded by the
explicit per-OS correction above, not by a native-port or certification program.

Linux `supported` declarations copy existing publisher platform/container
metadata; they do not newly certify devices or accounts. Existing platforms,
runtime blocks, versions, images, package artifacts, capabilities, safety gates,
dependency edges and published assets are unchanged. The preservation check
compares every manifest outside the two deployment metadata fields against
canonical JSON from the pinned source.

Awair's separate signed native pilot remains guarded by Core's pilot service;
generic candidate metadata does not broaden or revoke that pilot. Waste
Collection's unsigned worker fixture is still not full Core onboarding.

## Findings, not packaging guesses

- MQTT, Matter.js, go2rtc/FFmpeg, Wyze's upstream container and Zigbee2MQTT
  retain container-oriented recommendations; a native parent does not force
  native companions.
- GPS, Atmotube, BLE and serial controllers require actual selected
  adapter/backend paths. NUT is a network upsd client and Huawei Solar's slice
  is Modbus TCP; neither is turned into a USB-driver task.
- BACnet/KNX interfaces, Matter IPv6/multicast, discovery and media UDP need
  topology-specific evidence. Docker Desktop is not Linux host networking.
- OAuth/API keys, MFA, provider caching/limits, selected-device identity,
  freshness and opt-in writes remain per-package requirements.
- ThinQ simulator-only evidence, Tuya's lack of certified models, unofficial
  Sense/WeatherXM APIs and camera monitoring-versus-playback limits are retained.
- Dyson's scaffold, mock-only I2C/SPI and quarantined LLM Vision remain blocked;
  building an EXE or container cannot supply missing implementations.

### Dependency changes deliberately not guessed

Android TV's source describes optional ADB, but its existing install-contract
test **explicitly requires automatic sidecar installation**. Modbus likewise
documents installation of an idle serial service even for network transport.
Changing a boolean alone would rewrite tested provisioning behavior without
implementing transport-conditional installation. Those requirements stay put
and are flagged for a separate conditional dependency contract.

Bermuda consumes an explicit HTTPS gateway URL/token; managed versus supplied
remote gateway ownership is not resolved by adding an automatic dependency.
Its missing managed-service declaration is recorded, not silently invented.

## Scope and repeatability

Baseline: `403ae0011f7f31be72e869d70bab90c698b2cb3e`.
Before this metadata-only rollout, the earlier 294-input source inventory was
cross-checked: 289 inputs still matched; the five changed inputs were the already reviewed Waste/rtl_433
README/manifest changes. This is packaging/source triage, not a fresh exhaustive
audit of all application logic, historical releases or physical models.

The new baseline records current metadata, README, Dockerfile and language
dependency files plus selected transport/scaffold evidence. Hashes use UTF-8/LF
text and canonical JSON, so Windows checkout line endings do not create false
changes. A baseline is evidence, not a permanent prohibition on legitimate
future app changes: re-review changed packages before regenerating the report.

`scripts/review_deployments.py` never writes manifests. It emits reviewable
patches and can generate only baseline/report artifacts. It checks complete
package coverage, current review metadata, source-input drift and preservation
of all non-deployment fields. It rejects unfamiliar review/execution changes
instead of overwriting them.

```text
python scripts/review_deployments.py
python scripts/review_deployments.py --report
python scripts/validate_apps.py
python -m unittest discover -s tests -v
```

`--capture-baseline` derives evidence from the explicitly pinned Git commit,
never live devices/accounts or runtime configuration. Review metadata validation
is part of normal app validation; the preservation/drift check is an explicit
review checkpoint, not an automatic rewrite of future releases.

No Windows executable runtime blocks, production support claims, registry
promotion, scans, device writes, installations or publication were added.
Missing devices do not block fixture/software work and do not make fixture
results physical compatibility evidence. No blanket 24-hour soak is introduced.

## Checkpoint validation

- 25 repository tooling tests passed; all 68 packages passed metadata validation.
- All 58 manifests passed the non-deployment-field preservation check.
- Both review reports regenerated byte-identically.
- Both JSON Schemas accepted the metadata, and Core's actual parser accepted
  all 45 execution-option objects.
- Core comparison preserved all 58 Linux backend choices and the nine existing
  Windows proxy paths; all 41 Windows candidate sets stayed ineligible even
  with both host backends presented as available.
- Four hardware-deferred packages had no Windows execution options.
- Ruff passed for the new/changed review validator, review script and tests.

These are software/source-contract checks. No application runtime suite, cloud
account, physical model or real Docker Desktop container was newly qualified.
