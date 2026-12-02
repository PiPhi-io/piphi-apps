# Native executable builds through the PiPhi CLI

## Full-catalog rollout

### Build-only GitHub pipeline

`.github/workflows/native-catalog-build.yml` builds all declared Windows
executable candidates on `windows-2022` for app/catalog changes in pull requests
and on `main`, or on explicit dispatch. It uses the reviewed CLI merged in
`PiPhi-io/piphi_network_create#16`, pinned to commit
`26083dfdee48ebb941e92d3908a9c2b290108ec9`.
The Linux plan job validates complete catalog coverage before producing the
Windows matrix. Each app gets its declared Python minor version (including
IPP's 3.14), an isolated environment and a private source copy for dependency
preparation; at most four builds run concurrently.
It uploads unsigned EXEs and source/environment evidence as 14-day GitHub
Actions artifacts, never GitHub releases or registry entries. The workflow
does not sign, install or launch an executable, contact hardware, or change
runtime eligibility. CI outcomes must be read from the actual workflow run;
the existing local 43-build evidence does not assert that this new CI run passed.

`native-build-catalog.json` now accounts for **all 58 integrations and services**,
not just the two original pilots. Every row has a concrete build disposition:

- **44 executable candidates** with explicit Windows/amd64 Python profiles.
  These include BLE gateway and Modbus RTU software builds: lack of physical
  hardware is not a reason to skip dependency/packaging work.
- **6 Docker-preferred services** retain their actual broker/controller/
  decoder/media/upstream runtime packaging. A frozen wrapper alone is not
  an equivalent application.
- **4 implementation-blocked packages** remain blocked: Dyson, I2C, SPI and
  LLM Vision. Building mock/scaffold EXEs would obscure missing implementation.
- **4 toolchain-deferred packages** have explicit reasons and remain work:
  GPS (active Node/serialport runtime, not stale Python metadata), Matter parent
  (Node SEA/resources), Z-Wave JS controller (Node/native serial addons), and
  Atmotube (Go Linux BlueZ implementation needs a Windows backend).

The 10 widget packages use the existing widget build pipeline; they are not
Windows executables. Embedded widget assets are not automatically rebuilt or
qualified by a Python executable build.

### Catalog CLI

Use the updated CLI checkout on `feat/cli-native-binary-build`:
catalog implementation commit `0b384d0` (not npm-published).

```bash
node dist/index.js binary-build --plan --catalog native-build-catalog.json -C ../piphi-apps
node dist/index.js binary-build --run --catalog native-build-catalog.json -C ../piphi-apps --python-map C:/private/python-map.json --output C:/private/fresh-catalog-build
```

The map is a JSON object from package ID to the absolute Python executable in
that package's prepared environment. Incompatible constraints must not be
combined: Android TV/ADB/Tuya pin runtime-kit 0.8.1 while other apps require
0.11.1 or a compatible range. Preparation installs each app's declared
dependencies and pinned PyInstaller into isolated temporary environments; no
dependency bounds, lockfiles or Python requirements are loosened. IPP requires
Python 3.14, not the local default 3.12.

The CLI validates complete repository coverage and all candidate profiles
before spawning any build. It runs at most two builds concurrently, preserves
per-app logs and source/environment evidence, continues after individual
failures and returns a nonzero exit when candidates fail or lack prepared
environments. `catalog-results.json` retains every package, including explicit
non-executable dispositions. It never starts an application.

### Build probes are not Chief launch contracts

Awair/Waste retain their existing restricted `native:main` launchers. The
42 new profiles explicitly say `unqualified-development`, not `chief-pull-only`.
They identify the actual ASGI application from the reviewed Python/container
entrypoints and collect each app's package and protocol dependencies.
The development wrapper requires a token and explicit valid `PORT`, rejects
the unauthenticated bypass and binds loopback before serving the declared app.
This does **not** establish route-level auth, pull-only behavior, storage
privacy, callback/outbound authority, resource completeness, widgets, sidecar
bindings or safe production lifecycle. Each still needs its own runtime work.
No manifest support/status/runtime/service edge or release authority changes.

No generated executable is launched in this catalog pass. The previously
recorded Application Control block is preserved; no trust or policy changes
are attempted.

Source validation: all 58 catalog rows and 44 profiles accepted by the actual
CLI planner; JSON Schema validation passed; TypeScript compiled; 88 focused
CLI/profile/catalog tests passed; 27 app-tooling/source tests and all 68
package metadata validations passed; all 58 original manifest preservation
guards passed. The full CLI suite recorded 105 passes, the same two Windows
harness failures (CRLF snapshots and POSIX `gh` stub), and one existing signing
test skipped. None of these checks is an executable runtime test.

### Receipt verification without launching binaries

`scripts/verify_native_build_results.py` checks complete catalog-result coverage,
failure counts, declared profiles, source SHA-256 inventories, executable
SHA-256 values and Windows amd64 PE headers. It reads bytes only; it does not
load or execute an app, validate Authenticode, or qualify runtime behavior.

```bash
python scripts/verify_native_build_results.py C:/private/catalog-build --output C:/private/catalog-verification.json
```

The output must be a fresh file outside this repository. Missing interpreters
and failed builds remain unsuccessful candidates in the verification receipt;
verification success does not turn those rows into successful builds.
The app-tooling/source/receipt suite now has 30 passing tests.

Local dependency preparation completed for 43 candidates, each with `pip check`
passing in its isolated Python 3.12 environment. IPP was recorded as
`interpreter-unavailable` for Python 3.14. The initial one-second preparation
attempt was interrupted and retained separately; the completed preparation is
`Temp/opencode/catalog-build-environments-02`. No application was started.

### Completed local executable batch

The CLI batch in `Temp/opencode/catalog-executable-builds-01` completed:

- **43 unsigned Windows amd64 EXEs built**, with 43 distinct binary digests.
- **1 unsuccessful candidate:** IPP, because the required Python 3.14
  environment is unavailable. No compilation was attempted with Python 3.12.
- All **14 non-executable dispositions** retained: six Docker-preferred,
  four implementation-blocked and four toolchain-deferred packages.
- The CLI deliberately returned exit code **1**, not an all-success result,
  because the IPP candidate could not be built.

Independent read-only verification accepted all **58 result rows**, all
**1,074 recorded source-input hashes**, all **43 executable hashes**, their
Windows amd64 PE headers and their matching profiles/plans. Total executable
size is **810,078,195 bytes**. All 43 build-info records also matched the
current compiled CLI builder digest. These are build/byte checks, not runtime,
dependency-closure, Authenticode, hardware, onboarding or distribution tests.
No executable was launched during this batch or its verification.

Local evidence, retained outside Git:

- `catalog-build-environments-02/preparation-results.json` and `python-map.json`
- `catalog-executable-builds-01/catalog-plan.json` and `catalog-results.json`
- `catalog-executable-builds-01/<package-id>/`: EXE, build plan, source/environment
  inventories and evidence; each package also has a separate log/result row.
- `catalog-executable-verification-01.json`: complete independently verified
  inventory, including all 43 individual executable digests.

All paths above are relative to `AppData/Local/Temp/opencode`.
Evidence anchors:

```text
catalog SHA-256:
bd761b3f7561c92f5e85b0f99bb1ea4a63d6b2ebd8aa0c34e92df4a550331103
batch report SHA-256:
963db31468f0e9e1fd3b80c861a901355d1cb47364e492425a22f81cb6040c67
verification receipt SHA-256:
7894b300e5c7d3fcaca68b27ef2a7d5e9353f9be4bfbb9dca218cd525d590d8c
compiled CLI builder SHA-256:
f8a597876b4b86a56332eec4ddc2e7c1e354bb70e2c5eaa6eac0407d57b50eb2
```

Dependency preparation generated setuptools `.egg-info` metadata under the
433 MHz and Airthings `src` directories. These are untracked generated inputs,
not source edits or committed release artifacts; they are retained because
the batch source inventories include their hashes. Future preparation should
build wheels from private source copies to avoid this setuptools side effect.
The CLI's own work/spec/cache/output directories stayed outside the apps.
The first batch launch was cancelled by a tool-location shutdown before an
output directory existed; the successful retry produced the evidence above.

Remaining executable-build work: provide an approved Python 3.14 environment
for IPP; implement reviewed Node/resource/native-addon packaging for GPS, the
Matter parent and Z-Wave JS; implement the missing Windows BLE backend before
claiming a Windows Atmotube runtime. None is converted into a support claim
by the successful Python packaging batch.

## Merge-CI dependency repairs

PR #182's first full App CI run (`46954522420`) was **not green**. Four
jobs failed: camera-stream hit a Docker Hub TLS-handshake timeout while
starting BuildKit; Matter and Z-Wave JS failed their unchanged production
audit gates; MQTT's container smoke build rejected its old OpenSSL APK pin.

The narrow source fixes are:

- Matter and Z-Wave JS: lockfile-only `cross-spawn` 7.0.6 → 7.1.0 for
  [GHSA-ghv9-86vm-4v8m](https://github.com/advisories/GHSA-ghv9-86vm-4v8m).
  Existing parent dependency ranges accept the fix; package manifests,
  dependency names, engines and child dependency ranges are unchanged.
  The registry tarball's SHA-512 integrity was independently verified.
  A fresh npm registry bulk-advisory query over production lockfile packages
  found no high/critical advisories after this pin change. Z-Wave JS retains
  moderate minimatch advisories; this is not an all-vulnerabilities-cleared claim.
- MQTT: exact `OPENSSL_VERSION` APK pin 3.5.9-r1 → 3.5.10-r0 to match the
  packages now available in Alpine 3.23. Broker version, base-image digests,
  authentication, service edges and manifest support declarations are unchanged.
  This is recorded as an explicit old/new Dockerfile digest amendment in the
  review policy/report, preserving the original pinned baseline rather than
  silently replacing it or relaxing source/manifest preservation checks.
- Camera-stream: no application changes for the external TLS timeout; a
  subsequent CI run must establish recovery.

Audit thresholds and failing tests are not disabled or waived. The original
failed run remains evidence, and new CI must validate the changed commit.
Local tooling now has 32 passing tests, including fail-closed source-amendment
guards. Container smoke/build results require the actual Linux CI rerun.

The first Windows catalog CI run (`46954522564`, source `4b42e72`) also
remains a failed run: 43 target builds succeeded, but IPP's dependency preflight
rejected a collection-module name. The `aioipp` distribution was installed
successfully on Python 3.14.10; its import namespace is `pyipp`, which the app
already uses, not `aioipp`. The profile now collects `pyipp`, preserving the
distribution and Python requirements. Source tests guard that distinction.
The original failed IPP artifact contained only a build plan, not an EXE.
The workflow now uploads success EXEs/evidence only after successful builds,
with separate `failed-build-evidence` artifacts for failures. The corrected
profile still needs a successful fresh Windows CI build.

The subsequent full App CI run (`46958769737`, source `4d8a2ee`) passed the
Matter and Z-Wave audit/test/container jobs and recovered camera-stream, but
MQTT's release test still asserted the old OpenSSL pin. That test now asserts
the new exact `3.5.10-r0` pin; no pin/provenance/privilege or auth assertion was
removed. All three MQTT release-contract tests pass locally after this change.
Its full container smoke result still requires the next actual CI run.

## Original two-profile evidence

The CLI source in `PiPhi-io/piphi_network_create` adds existing-app profile
support to `piphi binary-build`. This is separate from its original scaffold
generator. Use a checkout containing `native-binary-build.v1.schema.json`;
the new flags have not been published to npm by this work.
Implementation: commit `8d63526`, branch `feat/cli-native-binary-build`.

Initial Windows/amd64 profiles:

- `apps/integrations/piphi-network-waste-collection/native-build.json`
- `apps/integrations/piphi-network-awair-element/native-build.json`

These select each app's existing restricted `native:main` entrypoint, **not**
its container launcher. Existing build scripts, package/release metadata,
deployment candidates, supported platform lists and admission rules are unchanged.

## Build

First prepare an isolated Python 3.12 environment with the selected app's
declared dependencies and `pyinstaller==6.20.0`. Use trusted package sources.
The CLI does not install dependencies or select a Python interpreter silently.
Build dependencies can execute code: this workflow is not a sandbox.

From an updated, built CLI checkout:

```bash
node dist/index.js binary-build --plan -C ../piphi-apps/apps/integrations/piphi-network-waste-collection
node dist/index.js binary-build --run -C ../piphi-apps/apps/integrations/piphi-network-waste-collection --python C:/private/build-venv/Scripts/python.exe --output C:/private/fresh-waste-build
```

Use the Awair app directory for its profile. Targets must match the build
host and interpreter; cross-compilation is not supported. `--plan` writes
nothing. `--run` requires an unused output directory outside the app and never
cleans an existing directory. Bare generation refuses apps with a reviewed profile.

Outputs include the unsigned EXE, source SHA-256 inventory, declared
entrypoint/target, builder digest, Python/PyInstaller versions and installed
dependency inventory. Work/spec/cache files stay outside the app.
These are development evidence, **not** a complete SBOM, locked/reproducible
release, signature, runtime certification or authorization to install.

## Initial local evidence

Both profiles produced Windows/amd64 EXEs with Python 3.12.10 and
PyInstaller 6.20.0 using the CLI's `--run` path:

- Waste: `cli-waste-native-build-01/waste-collection-windows-amd64-unsigned.exe`
- Awair: `cli-awair-native-build-01/awair-element-local-api-windows-amd64-unsigned.exe`

These folders are under the local `AppData/Local/Temp/opencode` directory,
not committed or published. Their JSON evidence records exact inputs and
resolved dependencies; Awair used a newly prepared isolated environment.
PyInstaller emitted an optional `tzdata` hidden-import warning for Awair;
this build has not demonstrated timezone behavior.

The first runtime smoke launch (Waste) was rejected by Windows Application
Control with WinError 4551, before application startup. The smoke run stopped:
no new health/auth/loopback checks passed, and Awair was not launched.
No policy, trust settings, signing keys or admission controls were changed.
Earlier pilot qualification does not automatically transfer to these new bytes.

TypeScript compilation and 83 focused CLI/build-profile regression tests passed.
The broader CLI run had two unrelated Windows harness failures: checked-out
CRLF snapshots compared to LF output, and a POSIX-only `gh` stub test. One
existing signing test was skipped. The catalog checker still verified all
58 manifest preservation guards, and all 68 package metadata validations passed.

## Qualification beyond packaging

Add a profile only after reviewing the app's executable entrypoint, resource
files, dependency closure, loopback/authentication contract and sidecar needs.
MET Norway now has a development ASGI build profile rather than using its
ordinary `0.0.0.0` launcher; it still needs a qualified native launch contract.
Docker-preferred/hardware-deferred/blocked packages do not need blanket EXE
conversion. Build-time source checks do not require physical hardware; later
device/account-specific claims require separate evidence.

Approved executable runtime checks, complete per-app onboarding/history
qualification, signing and distribution remain separate follow-up work.
