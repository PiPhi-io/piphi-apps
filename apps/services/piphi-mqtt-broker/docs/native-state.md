# Native private-state foundation candidate

This source-only API is not a launcher, installer, state-root provisioner,
credential transaction or enabled backend. Container behavior is unchanged.

## Hosted result

Source **`c5fe56696cd0ff1675ad883eef292412d94ca86e`** passed
[run 47219658134](https://github.com/PiPhi-io/piphi-apps/actions/runs/47219658134):
Windows x64, macOS ARM64 and macOS Intel each built and passed **20 tests,
zero failures and zero skips** (16 configuration/privacy plus four foundation
tests). These include real disposable state, process contention/crash remnants,
private writes and normal-cadence old-or-new replacement observations.

Full logs are retained as `state-ci-144658243068.log` (ARM Mac),
`state-ci-144658243561.log` (Windows) and `state-ci-144658243764.log` (Intel Mac)
beside the local candidate logs. This establishes the bounded source milestone,
not broker-runtime or power-loss qualification. Local failures recorded below
remain historical evidence; they were not relabeled successful.

## Scope

`withNativeState(plan, action)` checks the already provisioned instance, creates
an exclusive `.piphi-owner.lock`, repeats privacy inspection while owning it,
and supplies a scoped capability:

- `createPrivate(relativePath, bytes)` refuses to overwrite an existing file.
- `replacePrivate(relativePath, bytes)` publishes a complete private sibling
  file with same-directory replacement; a missing destination is created
  exclusively.

Only `config/…` and `data/…` paths beneath the instance are writable. Parents
must already exist. Secret input paths and the root ownership marker cannot be
written through this API. Payloads are limited to 1 MiB and copied before
asynchronous work. Queued writes finish before ownership is released; retained
capabilities reject new calls after their callback returns.

Windows creation uses an explicit current-user owner and protected DACL at
`FileStream` CreateNew time, before receiving bytes through stdin. No password
is embedded in command arguments, child environment or PowerShell source.
The fixed OS PowerShell host uses direct .NET calls with module autoloading
disabled. macOS uses exclusive `0600` creation beneath the preflighted private
root. Both retain the existing ACL/alias/ownership policy.

Windows replacement uses `File.Replace` for an existing destination and
non-overwriting `File.Move` for a new one. The optional backup path must use
PowerShell's `NullString.Value`: ordinary `$null` is converted to an empty
string by the .NET method binder and raises `ArgumentException`. This was
reproduced locally with synthetic files before changing the implementation.
macOS uses same-directory rename for replacement and exclusive link/unlink
publication for a previously absent name.

## Ownership and failure behavior

The lock contains an unpredictable token. Contenders never overwrite it.
Release checks both file identity and exact marker bytes; a changed or replaced
marker is not deleted. Crashed, malformed and ambiguous markers block takeover.
Automatic stale-lock recovery is intentionally absent, not inferred from a PID.

If a worker cannot confirm process cleanup, `NativeStateRecoveryRequired`
deliberately preserves its ownership marker. Its generation transaction is not
rolled back while a process may still be using that generation. This explicit
recovery-required path is distinct from an ordinary callback failure.

This is cooperative per-instance exclusion, not a sandbox against simultaneous
same-user/admin filesystem mutation. Full privacy checks are snapshots; the
governed lifecycle and recovery design remains separate.

Precommit failures leave the previous destination intact. Cleanup is limited
to a successfully created temporary file still matching the operation's file
identity. Ambiguous/partial helper failures can leave a private remnant rather
than deleting an entry whose ownership cannot be established. A failure after
publication can mean the new complete file is present; callers must not assume
an error means no commit.

Files are flushed before publication. macOS additionally syncs directories.
Windows directory-metadata/power-loss durability is **not claimed** from a file
flush. This API alone does not establish a crash-safe multi-file credential/TLS
transaction, live reload, recovery takeover or broker readiness.

## Proportionate checks

Focused tests cover competing independent processes, crash remnants, changed
ownership markers, callback failure/release, private byte-exact creation,
collision preservation, old-or-new replacement observation, expired capability,
confinement and the payload bound. Existing actual-host privacy/alias tests are
reused through the shared disposable fixture helper.

The first behavioral run failed for the intended missing ownership
implementation (30 existing tests passed; 2 new tests failed). The inert bundle
test also rejected a missing `native-state.js` only after adding it to required
modules; the prior missing-module test failed as expected.

An initial combined verification command hit its overall 120-second wrapper
limit. This was not a helper deadline or a passing result. The next run allows
more time for the suite without increasing the 10-second production child
deadline. Hosted Windows/macOS qualification was still pending at that stage.

No blanket soak, exhaustive failure-injection framework, real broker, device,
service, trust change or publication is part of these checks. Unsimulated
power-loss and adversarial same-user races remain explicit limitations.

## Local source evidence

The next full run (`native-state-04`) built successfully and passed 33/34 app
tests. Its write/reader assertion failed behind an overly broad callback-error
wrapper; that failure is retained, not called a full-suite pass. The API now
preserves caller callback exceptions while continuing to redact its own
filesystem/helper failures. The observer samples at a normal 25 ms cadence
instead of a tight read loop; this is not a reader stress qualification.

Focused reruns of the current ownership/release and private-write/reader tests
both pass. The latter covers byte-exact creation, collision preservation,
old-or-new observations, missing-parent/path/bound failures and expired
capabilities. The earlier full run passed process contention, crash-remnant and
changed-marker checks. Direct pinned-Node TypeScript compilation passes;
62 tooling tests and all 58 deployment-preservation checks pass for this slice.
These are local source results, not a claimed all-target/full-suite green.

The three-target CI matrix runs the existing 16 preflight tests plus four
foundation tests; its passing result is recorded above. The current conservative
full-tree inspections are relatively slow on local Windows; no native startup
latency or power-loss durability claim is made.
