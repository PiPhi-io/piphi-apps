# Native executable builds through the PiPhi CLI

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

## Rollout beyond these two apps

Add a profile only after reviewing the app's executable entrypoint, resource
files, dependency closure, loopback/authentication contract and sidecar needs.
MET Norway is a next native-preferred source candidate, but its ordinary
launcher currently binds `0.0.0.0`; it needs a reviewed native launcher first.
Docker-preferred/hardware-deferred/blocked packages do not need blanket EXE
conversion. Build-time source checks do not require physical hardware; later
device/account-specific claims require separate evidence.

Approved executable runtime checks, complete per-app onboarding/history
qualification, signing and distribution remain separate follow-up work.
