# Native configuration candidate: local and hosted verification

Scope: continue draft Apps PR #184 with host configuration and permission
preflight only. No supported/selectable backend, artifact declaration, package
version, existing container source or runtime dependency changes.

## Qualified source revision

Hosted run [47212856702](https://github.com/PiPhi-io/piphi-apps/actions/runs/47212856702)
on **`e5232da5579f1fddfbebc31a3165b0b4655f603e`** passed all three actual-host
jobs: Windows x64 (`144634530532`), macOS ARM64 (`144634530092`) and macOS
Intel x64 (`144634530686`). Each built the source and passed **16 tests, zero
failures and zero skips**, including its real disposable filesystem/ACL tests.
The Windows module-free boundary probe also passed.

This qualifies only the source configuration/privacy preflight on those runners,
not a runnable native Mosquitto backend or every OS version. Windows tests
accepted private state, rejected Everyone-read grants and aliases, preserved
secret bytes, and did not repair inspected permissions. Both Mac jobs exercised
actual owner/mode/extended-ACL checks. Historical failures below remain recorded.
Full job logs are retained as `host-ci-<job-id>.log` beside the local receipts.

## Local Windows verification

- Frozen `package-lock.json` installed with scripts disabled into an external
  candidate copy; 52 dependency packages. Project dependencies/lock are unchanged.
- Existing Node **24.23.0** used from the approved external tooling directory.
  npm **11.6.2** was fetched from its public registry and its archive integrity
  checked against registry SHA-512 metadata before unpacking. No broker,
  vendor installer, new system runtime or service was installed.
- TypeScript build passes.
- **30 app tests pass**, including existing container config/identity/release
  tests, pure Windows/macOS path/policy tests, and real Windows DACL inspection
  on disposable state.
- The compiled native-specific CI subset passes **16 tests** on all three
  hosted targets above. This subset is not added again to the app test count.
- **62 repository tooling tests**, monorepo metadata validation (68 package
  records) and preservation checks for all 58 reviewed manifests pass.
- Frozen source/candidate bookends cover 43 files with zero input drift.
  Local receipt and build/test logs:
  `C:/Users/KelFor3xWin/AppData/Local/Temp/opencode/mqtt-native-config-tools-20261203/final-verification-17-evidence/`.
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

Run `47150131017` on `d531451` confirmed passes on **both** Mac architectures,
including extended-ACL rejection. Windows still timed out before the first
fixture marker, so explicit EOF alone did not resolve the hosted startup issue.
The next correction retains an allowlist of OS user-profile/temp variables for
PowerShell/.NET startup, while using fixed system PATH/module locations and
excluding broker secrets, Node options and caller module paths. A pure regression
checks that boundary. This remains subject to a fresh hosted Windows result;
neither failed run is waived and the 10-second utility deadline is unchanged.

The proposed environment allowlist is **not yet wired into production or fixture
permission calls**. A new CI-only probe compares inherited control, the current
minimal environment, the proposed allowlist, and a warm minimal confirmation.
It records only fixed phase markers and elapsed/status data. Actual filesystem
tests still follow with their original policy and deadline. This separates
environment propagation from cold startup effects before accepting another fix.

Run `47151933105` on `481f956` passed both Mac jobs. On hosted Windows, the
inherited control completed in 2682 ms, but current-minimal, proposed-OS-context
and warm-minimal each timed out at about 10 seconds with **no phase markers**.
The proposed allowlist is therefore insufficient; it has not been promoted.

The probe now performs a bounded, at-most-20-step environment-difference
reduction only when inherited startup succeeds and the restricted context fails.
It first confirms a full overlay, then reports remaining **key names only**,
with independent confirmation/removal controls where a single key is isolated.
No environment values, credentials or ACLs are logged. Actual permission tests
still run unchanged after diagnostics. This is root-cause investigation, not
an alternative passing test or a production fallback to inherited credentials.

Run `47154004764` on `5cb7c4e` passed both Mac jobs and reproduced the
Windows failure. Its reduction isolated `PSModulePath`: restoring that inherited
variable alone completed all four phases in 430 ms; removing it again timed out
with no markers. This establishes the environment dependency, not a safe final
module-path policy.

The next diagnostic classifies inherited entries against exact system module
directories and tests approved entries together and individually. Unrecognized
paths and all environment values remain unlogged. Production and fixture
permission calls remain unchanged; arbitrary inherited module paths will not be
accepted as the fix.

Run `47155770640` on `20f75fb` isolated approved system entries: the inherited
system-only set completed in 329 ms and the single fixed
`Program Files/PowerShell/7/Modules` entry in 296 ms. The single Windows
PowerShell Program Files and Windows system entries each timed out before
the first phase. Intel macOS passed; the ARM job timed out at 15 minutes without
executing tests, so this run does not qualify ARM.

The correction now wires the restricted environment into both production
inspection and disposable fixture provisioning. Module search uses only fixed
PowerShell 7 and Windows PowerShell system directories anchored to the validated
Windows drive, never caller PATH or inherited PSModulePath. This does not run
PowerShell 7, install it, or claim hosts without it are qualified. Other allowed
OS startup context is unchanged; deadlines and ACL assertions are unchanged.
An exact environment regression failed before the implementation change
(`final-verification-08-red`); fresh hosted results remain required.

Run `47192500595` on `f73adeb` passed both Mac targets. The proposed Windows
environment started the probe in 547 ms, but actual fixtures failed in about
500 ms with `CouldNotAutoloadMatchingModule` for `Set-Acl`, not a timeout.
The PowerShell 7 entry preceded the Windows PowerShell entry. The correction
reverses that order so the invoked Windows PowerShell host resolves its own
built-ins first while retaining the startup entry proven necessary on this
runner. No caller-controlled entries are introduced.

The probe now sets `ErrorActionPreference=Stop` and resolves `Set-Acl` as well
as inspecting ACLs: earlier markers could follow a nonterminating command error,
so those probe successes alone do not establish working ACL commands. Actual
filesystem tests were never waived. The path-order regression fails before
this correction (`final-verification-10-red`); fresh hosted qualification is
still required, including real fixture provisioning and read-only inspection.

### Module-free correction (supersedes module-path experiments)

Run `47193462831` on `ab8669e` passed both Mac jobs but Windows failed.
With strict probe errors enabled, even inherited-context ACL command discovery
failed; the Windows-first path order again timed out. Prior phase-marker-only
results must not be treated as working ACL inspection. Those failures remain
in the retained logs; none has been waived.

The user approved removing module dependency instead of continuing path-order
adjustments. Production now uses direct .NET Framework `File`/`Directory`
`GetAccessControl`, SID/ACE APIs and `Console` output inside the fixed Windows
PowerShell host. It invokes no cmdlets and disables module autoloading. The
child environment contains only validated `SystemRoot`/`WINDIR`, a fixed system
PATH and an empty `PSModulePath`; no profile/temp variables or caller modules
are inherited. JSON strings contain only `SecurityIdentifier.Value` tokens;
rights use invariant numeric formatting and booleans are fixed JSON literals.
The existing receipt validator, SID/DACL rules, 10-second deadline, output bound
and public static failure messages remain unchanged.

Disposable fixture ACL setup also uses direct .NET methods. Production remains
read-only; no real state ACLs are provisioned or repaired. The environment
regression failed first (`final-verification-12-red`). Local build, 30 app tests
and the strict module-free boundary probe then passed (`13-green`); `14-green`
repeats verification with final documentation/source bookends.

Impact: candidate inspector, its disposable fixtures, environment regression,
diagnostic probe and these docs only. No exported receipt shape, package module
list, manifest, backend eligibility, container CLI, macOS behavior or real state
format changes. Rollback is source-only while the candidate remains inert;
there is no deployed data migration to undo. Hosted Windows and both Mac jobs
still require fresh results before this revision can be called qualified.

Run `47210972541` on `03b1589` passed both Mac jobs and the strict module-free
Windows probe. Real Windows fixtures now reach recursive child inspection, but
fail there with the public static ACL error (root inspection completed). This
does not establish an owner-policy defect or permission-check success.

A test-only diagnostic now classifies owner equality on the six known newly
created fixture entries (root, config, data, secrets, identity and password).
Only booleans are logged, not paths, account names, SIDs, ACLs or secrets.
It does not modify ownership, change production policy or waive the failing
inspection. The next hosted result will test the hypothesis that the runner's
default child owner differs from its current user.

Run `47212363088` on `6bf2fb3` confirmed this hypothesis in both Windows
fixtures: owner equality was `[true,false,false,false,false,false]`. Both Mac
jobs and the strict Windows module-free probe passed, but actual Windows state
inspection correctly rejected the differently owned children. This is a
fixture-provisioning defect, not grounds to relax production ownership.

The fixture now sets the current SID as owner on exactly its six known new
entries, preserving their existing DACLs, then rereads and asserts all six
owners match. This occurs before hardlinks/junctions or broad-access mutations
are introduced. It never traverses or modifies real state or external paths.
Production code and privacy policy are unchanged. The prior hosted failure is
the behavioral red evidence; fresh hosted qualification is required to prove
the fixture correction works on that runner.
