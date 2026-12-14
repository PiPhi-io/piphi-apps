# Awair Element Windows native pilot

## Native pull-only revision 0.1.17

Revision 0.1.17 supersedes 0.1.16: reconstructed clients retain the expected
device UUID after a connection failure or identity mismatch. A different Awair
at the saved IP must remain unavailable across repeated reconnect attempts.

The native entrypoint now forces `PIPHI_AWAIR_NATIVE_PULL_ONLY=true`. In this
mode there is no mDNS browsing, Core startup synchronization, outbound SDK auth
bootstrap, telemetry push or event-ingress route. Chief's per-launch credential
is inbound-only; Core pulls readings over the authenticated Chief channel.
Linux/container behavior remains unchanged unless this explicit mode is selected.

`POST /device-info` accepts one local host and returns only its reported Awair
Element UUID and firmware (never SSID/MAC/Wi-Fi settings). Direct-IP native
configuration uses the actual `awair-element_<number>` identity, checks it before
accepting configuration, and checks it again before each read. An identity change
marks the previous state unavailable/stale rather than adopting another device.
Native configuration is memory-only; Core retains the desired configuration and
must explicitly apply it after each launch. Outbound telemetry authentication and
automatic restart reconciliation remain separate, unimplemented native gates.

The native bundle endpoint allowlist excludes discovery, commands and events.
The release remains signed with the existing **development-only** certificate,
not a production publisher. No Linux image publication is implied by the source
version bump. Thirty-one app tests, Ruff and mypy pass for this revision; physical
evidence must come from a separate, explicitly addressed device qualification.

The separate Core browser harness subsequently passed read-only direct-IP testing
on one Awair Element with firmware 1.4.1, through full Core/PostgreSQL, real Chief
and the signed public 0.1.17 EXE. It applied configuration, read all six primary
metrics, restarted the worker, explicitly reapplied Core's saved config and read
again before stop/uninstall. Evidence stays in the local OpenCode temp directory
(`awair-native-physical-ui-0.1.17.json`), not this repository. Device/network
identity is not published. This does not establish physical reconnect, an
unattended service, automatic rehydration or general firmware/platform support.

This is a real build of the existing Awair integration, not a replacement mock
integration. It exercises the integration author's packaging workflow without
requiring Docker or a Python installation on the eventual user's machine.
It does not advertise Windows support in the published integration manifest.
The existing Linux OCI release path is unchanged.

## Build and test

From this app directory on Windows x64 with Python 3.12:

```powershell
python -m pip install pdm==2.29.7
pdm install --check -G dev -G binary
pdm run pytest -q
pdm run python scripts/build_binary.py --clean
pdm run python scripts/smoke_binary.py
```

The output is `dist/binary/awair-element-local-api-windows-x86_64.exe`.
The root `awair-windows-binary.yml` workflow builds and uploads that **unsigned**
executable as a GitHub Actions artifact. Nested app workflows do not execute in
a monorepo, so the workflow lives at the repository root.

The build scripts originated from `PiPhi-io/piphi_network_create` CLI 0.6.1,
using `piphi binary-build -C <app-directory>`, then were adapted to this legacy
package's real name, resources and entrypoint. The upstream generator currently
duplicates `[project.optional-dependencies]` if that table contains only `dev`,
and infers `awair_element_local_api.main` rather than this app's existing
`com_piphi_await_element` package. `piphi native init` currently requires a
root `manifest.json`; this app uses `src/manifest.json`. Do not rerun generation
over these adaptations without reviewing the diff.

## Execution contract

- Binds only `127.0.0.1`; `PORT` defaults to 3665 and can be assigned by the host.
- Requires `PIPHI_INTEGRATION_INTERNAL_TOKEN` at startup.
- Refuses `PIPHI_ALLOW_UNAUTHENTICATED=true`, including for this pilot.
- `/health` is public; protected routes require `X-PiPhi-Integration-Token`.
- Defaults writable state to `%LOCALAPPDATA%/PiPhi/awair-element`.
- A host managing multiple instances must assign separate
  `PIPHI_AUTOMATION_LEDGER_PATH` and `PIPHI_CONFIG_SNAPSHOT_PATH` values in its
  protected writable state area. The immutable artifact directory is not state.
- The production manifest's Linux-only support declaration is intentional.

The smoke harness launches the actual EXE in an unrelated temporary working
directory, uses an ephemeral token and port, checks health, bundled manifest,
401 rejection and authenticated diagnostics, and terminates its process tree.
It does not require or simulate an Awair device, and it does not claim Chief
containment or real device qualification.

## Chief-installable publication is a separate gate

Committing and pushing source does not make Chief clone or execute the repo.
The unsigned EXE is useful for development, but is **not** an admitted native
artifact. Do not disable signature verification to install it.

`native-bundle.windows-amd64.example.json` is an authoring example, not an
installable artifact manifest. Before packaging:

1. Choose an unused pilot release tag/URL and reviewed source commit.
2. Replace the signing identity with a real installed Authenticode certificate
   subject; provision Windows SDK `signtool` and `syft`.
3. Confirm the endpoint allowlist against the integration's actual API.
4. Resolve Chief's protected per-instance token provisioning and header forwarding.
   In the Chief checkout inspected during this pilot, `VirtualHttpDispatcher`
   forwards Content-Type and Idempotency-Key, not Awair's required token header.
   Its static bundle environment is not a place to publish secrets.

With the authoring CLI installed and configured, package on Windows x64:

```powershell
piphi native package -C . --config native-bundle.windows-amd64.example.json --source-revision <reviewed-commit-sha>
```

Then use `piphi native validate` and `piphi native conformance` on the emitted
artifact-set manifest. Once reviewed, publish the complete output with
`piphi native publish` to the pilot GitHub Release, not to Git source history.
Chief must independently verify it against an explicit local trust policy.
Core must select/provision the artifact through its native lifecycle flow;
publication alone is not catalog registration or installation.

## Qualification still required

The **Awair Windows executable pilot** workflow validates the unsigned signing
handoff on pull requests. A manual dispatch on `main` also retains
`awair-windows-amd64-signing-input-<commit>` for 14 days. It contains the
smoke-tested executable and `signing-input.json`, which records its SHA-256,
package version, source commit, and the bundle configuration and manifest
hashes. The handoff is input to production Authenticode signing; it is not a
Chief artifact set or a public release.

The build embeds the manifest's product name and version in the Windows
executable and CI checks both before staging it. This supports the metadata
restrictions in the [SignPath Foundation free OSS program](https://signpath.org/terms).
Awair is MIT-licensed; the Foundation still needs to approve the app and the
exact Windows distribution scope before its certificate can be used.

- Authenticode signing, SBOM/provenance and Chief admission.
- Authenticated Core → Chief → worker calls and secret redaction.
- Native Chief start/stop, crash reporting and whole-tree cleanup.
- Real Awair Local API readings, mDNS on the intended Windows network/firewall
  profile, restart persistence and reconnect behavior.
- Upgrade/rollback with preserved per-instance state.

The original build/smoke evidence alone makes no macOS, physical hardware or
production native support claim; the limited later device evidence is above.

## Local development signing

`scripts/setup_dev_signing.ps1 -TrustForCurrentUser` creates a 90-day,
non-exportable RSA code-signing key in `Cert:\CurrentUser\My`. It explicitly
trusts only that certificate in this user's Root and TrustedPublisher stores.
This changes this user's Windows trust, not machine-wide trust. The script
reuses its recorded certificate on subsequent runs and never exports a PFX.
It must not be used to establish production publisher trust.

The public certificate and thumbprint record live outside Git under
`%LOCALAPPDATA%\PiPhi\dev-signing\awair-element`. The generated Chief test trust
policy is a proposal only: no service configuration or environment is changed.
The authoring config is generated under ignored `dist/`.

With Windows SDK `signtool`, `syft`, and the PiPhi CLI on PATH:

```powershell
.\scripts\setup_dev_signing.ps1 -TrustForCurrentUser
piphi native package -C . --config dist/native-bundle.windows-amd64.dev.json --output-dir dist/native-dev --source-revision <reviewed-commit-sha>
```

Validate/conformance-check the resulting artifact set, then smoke-test the
extracted signed executable with `scripts/smoke_binary.py --binary <exe-path>`.
Only this configured user can validate the self-signed certificate as trusted.
A Chief Windows service running under another account does not inherit that
trust. Do not import the development certificate machine-wide to work around it.

To end the pilot, remove **only the recorded thumbprint** from this user's Root,
TrustedPublisher, and My certificate stores using Windows Certificate Manager
(`certmgr.msc`), and remove any explicit Chief test signer authorization.
Removing My also removes access to the signing key. Do not remove other
certificates or distribute this key to CI.

Development signing does not resolve the separate Chief token-injection and
header-forwarding blocker, nor qualify production Windows support.

### Local signing result (2026-11-30)

The Windows x64 pilot built from source commit
`54199bf0d0d336a428b81e071057b8f72e4130d1` was packaged locally with:

- Windows SDK BuildTools NuGet package `10.0.28000.2957` (Microsoft-signed
  `signtool` verified before use).
- Syft `1.57.2` (download checked against the upstream SHA-256 checksum).
- Authoring CLI `0.6.1` built from the checked-out `piphi_network_create` source.
- Current-user-only signer `PiPhi Awair Development - fe65ad5b09c7`, certificate
  thumbprint `5C7F4CAB2AE0687EAB346FE09930690BEC755AB0`.

The non-exportable signing key expires on 2027-02-28. The public development
certificate was trusted only in this user's Root and TrustedPublisher stores,
after interactive Windows confirmation.

Observed results:

- `signtool verify /pa /v`: success, zero warnings/errors, DigiCert timestamp.
- Extracted EXE `Get-AuthenticodeSignature`: `Valid`, timestamp present.
- Native artifact-set validation and portable conformance: passed.
- Extracted signed EXE smoke test: health, bundled manifest, 401 rejection,
  and authenticated diagnostics passed outside the source directory.

The ZIP, artifact-set JSON, SPDX JSON, in-toto provenance and conformance report
are in ignored `dist/native-dev/`. The signed EXE is inside that ZIP (and under
`dist/native-dev-extracted/bin/` locally); the original `dist/binary/` EXE remains
unsigned. No release asset was uploaded and no Chief service policy activated.
The conformance report correctly remains `not_qualified` for native lifecycle.
