# Native development worker

This is an explicit development entry point, not an enabled managed backend.
It connects the existing private-state and generation code to process startup,
MQTT readiness, commit and shutdown. The Linux container CLI is unchanged.

## Docker default, native optional

The intended deployment experience is Docker as the straightforward default
when available, with native execution as an optional Docker-free path. Docker
Desktop's Linux-container backend can run the existing Linux broker image on
Windows. This direction does not itself enable a managed Windows backend or
change the catalog/manifest's current eligibility.

Several native brokers can share one Mosquitto executable. Give each instance:

- A different private `--state-root` (configuration, identity and data stay local).
- A different listener port, set per process with `PORT` or `MQTT_PORT`.
  If both are set, `PORT` takes precedence.
- Its own secret inputs beneath that root.

The worker never registers a global service or uses the installed default
`mosquitto.conf`. Shutdown targets its owned process, not all Mosquitto processes
on the machine. Reusing an owned root is rejected; an occupied listener port
fails startup instead of stopping the other broker. A Docker broker and a native
broker can coexist under the same port/state separation rules.

### Try two disposable instances

After `npm run build`, run:

```text
npm run native:smoke -- --binary <absolute-mosquitto-path> --sha256 <reviewed-sha256>
```

This developer demo uses two private temporary roots, two distinct loopback
ports and synthetic credentials. It waits for both real MQTT round trips,
stops both brokers, checks their persistence databases and removes successful
fixture state. A failed demo retains only its own diagnostic fixtures. It never
installs software, registers a service or stops an existing broker.

## Run with an existing binary and private state

Use Node 24 and an existing Mosquitto 2.0.22 binary whose SHA-256 you have
reviewed. Supply the already provisioned private instance root and native MQTT
configuration, including secret-file paths, through the existing native
configuration contract. The worker does not install software, create a state
root, register a service, download a binary or alter trust.

```text
npm run native:dev -- --state-root <absolute-private-root> --binary <absolute-mosquitto-path> --sha256 <reviewed-sha256>
```

Or use `node dist/src/native-cli.js --development` with the same options after
building. `--help` prints the options. LAN binding still needs the explicit
`--allow-lan` option; loopback remains the default. No plaintext password is
accepted on the command line. All secret inputs remain private files.

The executable path is absolute, unaliased and hash checked, never looked up on
caller PATH. This developer-supplied hash is **not** signing, dependency closure,
publisher verification or Chief admission. No vendor binary is bundled by this
source change.

## Connected lifecycle

1. Acquire the instance owner and load health credentials into worker memory.
2. Prepare and activate one complete candidate generation.
3. Check listener availability and persistence free space, then start the
   supplied broker with that generation's config and a stripped environment.
4. Retry authenticated MQTT subscription/publish round-trip readiness within
   the startup deadline, with TLS verification and health mTLS material when
   configured. A TCP connection alone is not readiness.
5. Commit only after readiness and while the child is still alive; emit a small
   `ready` status containing generation id, pid and port.
6. Hold instance ownership for the broker lifetime. SIGINT/SIGTERM asks it to
   stop. Failed startup stops the child before rolling back the pending record.

The default readiness window is 10 seconds **after generation preparation**;
configuration generation is not advertised as part of that deadline.
Broker output is not forwarded as potentially secret-bearing public logs.

macOS children inherit a private `077` umask so broker-created persistence files
do not default to public modes. Windows requires a current-user default owner,
rejecting tokens that would create group-owned persistence files.

On macOS, shutdown signals the child's process group. On Windows, graceful
shutdown sets Mosquitto's own `mosq<PID>_shutdown` event, as implemented by
[2.0.22 src/signals.c](https://github.com/eclipse-mosquitto/mosquitto/blob/v2.0.22/src/signals.c).
Node's Windows `SIGTERM` is not treated as graceful. After the shutdown deadline,
the worker attempts forced cleanup and reports failure rather than a clean
stop. If even forced exit cannot be confirmed, ownership stays held until the
actual exit is observed, rather than releasing state under an unknown process.

Health passwords stay in memory and are cleared on exit where practical. Each
invocation prepares fresh credentials from inputs held stable under cooperative
instance ownership. A failed invocation does not automatically relaunch an old
generation with potentially changed health secrets.

## Real loopback result and remaining work

On Windows, two instances of the official Mosquitto 2.0.22 payload reached
authenticated MQTT round-trip readiness simultaneously on separate loopback
ports (59871 and 59872), using separate private state roots and one shared
executable. Both stopped through the native wrapper's graceful shutdown path;
each wrote its own 47-byte persistence database. Successful disposable state
was then removed. No installer was executed, no service was registered, and no
existing broker or trust setting was changed.

The official installer payload was extracted in an external temporary directory.
The executable was unsigned and used only for this explicit developer run, not
admitted as a signed distribution. This demonstrates the plaintext loopback
path and normal shutdown—not TLS sockets, session restoration, hard-crash
containment, other OS runtimes or release readiness.

Three focused tests also use real disposable
Node children for lifecycle order, cleanup and early exit, with transaction and
readiness adapters at their boundaries. A build and affected identity tests
cover the connected interfaces. This is not a broker/TLS socket test.

The broker now runs beneath a small guardian. It watches the owning worker's
IPC channel and stdin pipe; losing either requests shutdown even if the worker
was killed before running its own cleanup. The guardian owns the broker handle,
uses the same graceful shutdown path, then escalates if necessary.

The real Windows worker-kill run reached authenticated readiness, then killed
the owning worker abruptly. The detached guardian stopped Mosquitto 2.0.22,
which wrote its 47-byte database; the instance marker remained for explicit
recovery. Detaching the guardian matters: the first attempt lost the broker
without a database when it shared the worker's Windows process boundary.

If the guardian disappears without confirming broker exit, the worker reports
`manual-recovery-required` and retains both the instance marker and any pending
transaction. It does not roll state back beneath an unknown running process.
This is not an automatic stale-lock takeover.

Simultaneous guardian failure and worker failure, and Windows Job Object
kill-on-guardian-death containment, are not guaranteed by this Node guardian.
Normal-stop process-group/tree cleanup must not be mistaken for that guarantee.
Automatic stale ownership
takeover, service installation, unattended restart, old health-secret version
restoration, binary provenance/signing, and persistence/session qualification
remain separate work before managed admission.

The worker checks readiness once and watches process exit; it does not yet run
continuous liveness or rotate a running broker. Graceful exit is not proof of
power-loss durability or successful persistence writes. A broker dying after
commit leaves a committed generation but no advertised running worker.

The optional [portable development layout](native-portable.md) adds a bundled
Node launcher and manifest-based broker selection. Docker remains the intended
default route; a redistributable native release is still separate work.

## Chief development control

`--chief-control` is an explicit development-only owned-pipe mode. The worker
waits for a bounded, versioned start message before preparing state or creating
the guardian/broker. EOF before start launches nothing; EOF after start aborts
the worker lifecycle through its normal graceful cleanup. Malformed, extra or
oversized control input cancels the lifecycle.

Ready/stopped/recovery events include `piphi.mqtt-worker-control.v1` and are
validated by Chief. The generated `native-chief-contract.ts` comes from Chief's
authoritative Pydantic contract/export script; do not hand-edit it.

This allows Chief to assign containment before allowing descendants to start,
then request normal stop without treating Windows SIGTERM/TerminateProcess as
graceful shutdown. Chief's hard Job Object termination remains forced cleanup;
do not infer persistence or automatic stale-lock recovery from process exit.
Manual `native:dev` use without this flag retains its existing behavior.
Manifest eligibility remains disabled and this PR remains draft.
