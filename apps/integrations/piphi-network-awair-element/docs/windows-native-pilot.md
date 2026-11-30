# Awair Element Windows native pilot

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

- Authenticode signing, SBOM/provenance and Chief admission.
- Authenticated Core → Chief → worker calls and secret redaction.
- Native Chief start/stop, crash reporting and whole-tree cleanup.
- Real Awair Local API readings, mDNS on the intended Windows network/firewall
  profile, restart persistence and reconnect behavior.
- Upgrade/rollback with preserved per-instance state.

No macOS, physical hardware, or production native support is claimed.
