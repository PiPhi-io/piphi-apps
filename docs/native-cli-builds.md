# Native executable builds through the PiPhi CLI

## Full-catalog rollout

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
