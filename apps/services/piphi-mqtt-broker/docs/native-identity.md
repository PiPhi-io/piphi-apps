# Native credential/TLS transaction candidate

This source-only layer builds on the qualified private-state foundation. It is
not wired to a launcher or backend selector. It does not start/reload Mosquitto,
provision real instance roots, install software or alter host trust.

## Hosted result

Source **`c2e3f37ba41c7a08a97119cc57d8d51f3b37c918`** passed
[run 47261414598](https://github.com/PiPhi-io/piphi-apps/actions/runs/47261414598):
Windows x64, macOS ARM64 and macOS Intel each built and passed **27 native
tests, zero failures and zero skips**. This retains the 20 foundation/preflight
checks and adds four identity plus three generation checks.

The generation case exercises actual private-file commit/rollback and tamper
rejection on each target. TLS parsing/key matching and pending-record recovery
are source checks, not live broker or network qualification.
Full logs are retained as `identity-ci-144801500843.log` (Windows),
`identity-ci-144801501147.log` (ARM Mac) and
`identity-ci-144801501314.log` (Intel Mac) beside the local candidate logs.

## Identity material

`native-identity.ts` adapts native secret paths to the existing **pure** policy
parser, then restores the validated native paths and original policy digest.
It never calls the Linux filesystem policy/password loaders. Existing workload
namespaces, reserved-topic restrictions and health principal rules are retained.
Single-principal behavior remains a separate legacy-compatible case.

Inputs are bounded regular-file snapshots while the transaction owns native
state: policy up to 1 MiB, passwords up to 8 KiB, TLS inputs up to 1 MiB each.
Secret paths must remain direct, unaliased descendants of the instance secrets
directory. Invalid UTF-8, empty passwords and embedded CR/LF/NUL are rejected;
trailing CR/LF follows existing behavior. Input/policy errors are static and do
not echo secret contents, paths or invalid principal values.

Password rows are computed in-process with PBKDF2-HMAC-SHA512, 12 random salt
bytes, 64 derived bytes and 210000 iterations:
`username:$7$210000$base64salt$base64hash`.
No plaintext password file, hashing subprocess, argv/env password or new runtime
dependency is introduced. An independent Python-derived synthetic vector checks
the format/derivation.

The pinned upstream references are Mosquitto 2.0.22
[`pw__hash`](https://github.com/eclipse-mosquitto/mosquitto/blob/v2.0.22/src/password_mosq.c)
and
[`output_new_password`](https://github.com/eclipse-mosquitto/mosquitto/blob/v2.0.22/apps/mosquitto_passwd/mosquitto_passwd.c).
This is source-format evidence, not a real-broker authentication claim.
Buffer copies owned here are cleared where practical; JavaScript/OpenSSL memory
is not claimed to provide guaranteed zeroization.

## Complete immutable generations

`native-generation.ts` writes fixed-role files directly into the preprovisioned
`config/identity` directory:
`generation-<uuid>.<role>`, followed by `generation-<uuid>.manifest.json`.
No new directory creation or Unix symlink pointer is needed.

Roles cover passwordfile, aclfile, broker.conf, and required CA/server/health
certificate/key snapshots. Before writing, Node crypto/TLS checks PEM parsing,
server/health key matches and secure-context construction. A generation broker
config references only its own snapshots, never a mixture of live secret input
paths and generated files.

The descriptor is written last and records fixed roles, SHA-256 values, sizes
and connection metadata—not password or key contents. Resolution checks complete
roles and file hashes. A returned generation exposes its broker-config path,
immutable role paths and connection settings; the config file is authoritative,
not reconstructed from potentially changed caller scalar settings.

Failed/incomplete candidates remain private and inactive. Old generations are
retained for rollback. Automatic pruning is deliberately absent.

## One-record switching

`withNativeIdentityTransaction(plan, action)` holds the existing native state
owner for the whole callback and supplies expiring, serialized methods:

- `prepare`: compile/snapshot a complete candidate without selecting it.
- `activate(id)`: validate previous/candidate and write a pending transaction;
  return the prospective generation, without starting a broker.
- `commit`: verify the owned transaction token and candidate, then select it
  as committed.
- `rollback`: restore the previous committed selection, including explicit
  null for a first-install rollback.
- `resolveCommitted`: resolve only a committed complete generation.

One privately replaced `config/identity/state.json` is either committed with a
nullable current id, or pending with transaction token, previous id and candidate
id. Password, ACL and TLS files are never independently swapped.

Leaving the callback without committing rolls back its own pending switch. A
later entry rolls back a valid interrupted pending record before exposing
committed state. Malformed records and missing/tampered referenced generations
fail rather than becoming an empty installation or a silently promoted
candidate. Another transaction's token is never committed or rolled back.
An explicit process-ownership uncertainty is the exception: it preserves the
pending record and ownership marker for manual recovery instead of rolling
back files still potentially in use.

This does **not** bypass a stale foundation ownership marker. A hard process
crash still blocks automatic entry until a separately governed ownership
recovery policy exists. The deterministic pending-record recovery check is not
a claim of automatic crash-lock recovery.

## Qualification boundary

Focused tests target native path/policy adaptation, an independent password
vector, malformed private input, TLS key mismatches, pending-record recovery,
and a real disposable generation commit/rollback/tamper case. Existing 20
native tests remain in the three-target CI matrix. No blanket soak or exhaustive
failure-injection framework is required for this source milestone.

The identity tests first failed for the intended missing implementation
(four existing identity tests passed, four native tests failed), then passed.
Generation tests likewise started with an explicitly unimplemented API.
The focused local run (`generation-02-green`) compiled and passed 11 tests:
four existing identity tests, four native identity tests and three generation
tests, including the real disposable commit/rollback/tamper case. Self-review
then deduplicated reads for shared principal-password and TLS-role input paths
within their respective snapshots. The affected rerun (`identity-03-review`)
compiled and passed eight identity tests; the two pure generation checks also
passed. The longer real transaction case was not repeated solely for that
read-cache adjustment. The subsequent hosted result is recorded above.

Limits: no chain-trust/revocation, external certificate policy, real-broker
authentication/TLS sockets, live reload, process containment, readiness or
signing/Chief admission claim. Windows directory metadata/power-loss durability
retains the foundation limitation; an error after publication may be ambiguous,
not proof that nothing changed. A future launcher must reapply current admission
and binding policy before using a saved generation. Health-client secret
versioning and runtime recovery remain lifecycle work, not implied by these
hash/ACL/TLS snapshot files.
