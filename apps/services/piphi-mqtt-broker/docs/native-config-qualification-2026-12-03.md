# Native configuration candidate: local verification

Scope: continue draft Apps PR #184 with host configuration and permission
preflight only. No supported/selectable backend, artifact declaration, package
version, existing container source or runtime dependency changes.

## Local Windows verification

- Frozen `package-lock.json` installed with scripts disabled into an external
  candidate copy; 52 dependency packages. Project dependencies/lock are unchanged.
- Existing Node **24.23.0** used from the approved external tooling directory.
  npm **11.6.2** was fetched from its public registry and its archive integrity
  checked against registry SHA-512 metadata before unpacking. No broker,
  vendor installer, new system runtime or service was installed.
- TypeScript build passes.
- **29 app tests pass**, including existing container config/identity/release
  tests, pure Windows/macOS path/policy tests, and real Windows DACL inspection
  on disposable state.
- The exact compiled CI test command also passes **15 native-specific tests**;
  this is a separate execution of a subset, not 15 additional unique tests.
- **62 repository tooling tests**, monorepo metadata validation (68 package
  records) and preservation checks for all 58 reviewed manifests pass.
- Frozen source/candidate bookends cover 42 files with zero input drift.
  Local receipt and build/test logs:
  `C:/Users/KelFor3xWin/AppData/Local/Temp/opencode/mqtt-native-config-tools-20261203/final-verification-02/`.
- The Windows fixture proves acceptance of a private root, rejection after an
  Everyone-read ACE is added, rejection of hardlinks/junctions and no
  permission repair or secret-content rewrite by inspection.
- macOS permission helpers have pure policy tests locally. Actual Intel/Apple
  Silicon filesystem/ACL checks are delegated to the new CI matrix; they are
  not claimed from a Windows run.

One initial build caught an inferred environment-map type without an index
signature. The first app test run passed 28/29: the fixture unnecessarily tried
to reprovision its already protected Windows root and failed a privilege check.
The fixture now provisions once and applies its negative ACE only to its own
temporary file. Neither failure was waived or relabeled green.

## Limits

This does not launch Mosquitto, inspect real vendor dependency closure, validate
broker TLS/authentication on a socket, provision real state, exercise credentials
transactions or qualify signing/Chief admission. State inspection alone is not
race-free authorization: exclusive ownership and lifecycle handling remain
unimplemented. Existing Linux shell entrypoint/secret restrictions are intact.

The macOS CI fixture separately exercises an extended ACL, then restores only
its own disposable fixture before testing POSIX-mode rejection. New workflows
perform source builds and tests, not publication, installation or broker startup.
Core's separate alpha-publication hold is unaffected.

## First hosted matrix result and transport correction

On `5194f71`, hosted run `47148741575` passed the Intel macOS job.
Windows passed the 13 pure checks but both filesystem tests timed out in
fixture provisioning: the redirected PowerShell process was killed at the
unchanged 10-second deadline with no stdout/stderr. The actual permission
inspector had not been reached. Apple Silicon was still queued at inspection.

Both production inspection and test provisioning now explicitly close the
child stdin pipe: neither helper has an input protocol. The fixture includes a
stdin-to-EOF regression and static phase markers so a future timeout can be
localized without printing paths or credentials. This addresses a possible
redirected-host wait; a hosted pass is still required to establish resolution.
No timeout, ACL requirement or assertion was relaxed. The failed hosted run is
retained, not relabeled successful.
