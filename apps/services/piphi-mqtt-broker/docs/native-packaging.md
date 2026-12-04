# Native packaging and configuration candidates

Catalog recommendations merged in Apps PR #183 as
`67534db9c9a538d62405313b4a2dfd124a9f24e0`. This follow-up starts an
**inert candidate bundle assembler**, followed by native configuration,
private-state/credential transactions and an explicit development worker.
It is not an installer or enabled managed backend.
Existing Linux containers and all manifest eligibility remain unchanged.

## Implemented

`scripts/package_mqtt_native.py` accepts an explicitly reviewed private staging
directory and emits a deterministic ZIP. It never downloads, launches or
installs upstream software, registers services, opens ports, generates passwords,
contacts devices or changes trust stores.

Each file must have a SHA-256, public HTTPS source URL and bundled license
reference in `bundle-input.json`. The assembler requires:

- Node, Mosquitto and `mosquitto_passwd` binaries.
- Compiled PiPhi config/identity/health/diagnostics modules, package metadata and
  an MQTT dependency inventory entry.
- Exact declared component versions. Mosquitto remains **2.0.22**, matching the
  existing reviewed source baseline. The new native candidate targets **Node
  24**, not the old container's Node 20; an exact maintained patch must be chosen
  during real artifact production. No Node binary is downloaded here.
- Independent Windows x64/ARM64 PE or Intel/Apple Silicon thin Mach-O headers.
  These are format targets, **not claims that upstream ships all four**.
- No symlinks, reparse points, hardlinked payloads, path traversal, case aliases,
  Windows device names, archive file/directory collisions or bundled state.
- Bounded file count/size, verified bytes frozen before archive creation and
  exclusive output creation so an existing user archive is never overwritten.

The generated receipt deliberately says `runtime_qualified: false`,
`signed: false`, `installable: false`. Header validation is not complete binary
validation, Authenticode/Developer ID verification, dependency closure, malware
scanning, source-to-binary provenance, vendor-version discovery or admission.
Declared versions/revisions are claims from the input lock, not introspected
executable facts. Tests use deliberately non-executable header fixtures.

The tool packages only inventory entries, not arbitrary staging contents.
Use a private staging/output parent controlled by the builder; it is not a
sandbox for concurrent attacker-controlled filesystem mutation. The ZIP's
permission metadata does not establish Windows ACLs or runtime state privacy.

## Native configuration and private-state preflight

`src/native-config.ts` exports a separate planner; the existing container
`loadBrokerConfig`, CLI, renderer and shell entrypoint are unchanged.

- The host owner supplies an absolute, per-instance root. Outputs are fixed
  descendants: `config`, `config/identity`, `data` and `secrets`; environment
  overrides cannot relocate them.
- Bind to `127.0.0.1` by default. `::1` is permitted; any other literal IP needs
  a separate host-policy flag. Hostnames are rejected rather than resolved.
- Credentials come from confined secret files or an auth-policy file, never
  `MQTT_PASSWORD` on the native path. Anonymous access remains forbidden;
  plaintext is still explicitly opt-in; TLS/mTLS and resource rules reuse the
  existing validator.
- Reject path traversal, prefix lookalikes, configuration-line injection,
  Windows UNC/device paths, alternate streams, reserved device names and
  normalization aliases. Spaces within path components are preserved, not
  shell-quoted into configuration values. Mosquitto 2.0.22's
  [`conf__parse_string`](https://github.com/eclipse-mosquitto/mosquitto/blob/v2.0.22/src/conf.c)
  consumes string values as the rest of the directive line.

`src/native-permissions.ts` inspects **already provisioned** state, without
changing permissions or reading secret contents:

- Require the actual target OS. Reject symlinks/junctions, canonicalization
  escapes, special files and hardlinked files. Traverse at most 4096 entries
  and 32 descendant levels, checking all state rather than just selected secrets.
- Windows: read SID-based .NET ACLs via the OS PowerShell utility, with a fixed
  script and the path supplied as data. Use direct .NET Framework APIs, not
  `Get-Acl`/`ConvertTo-Json` or module discovery. Module autoloading is disabled,
  the child module path is empty, and caller profile/temp/secret context is not
  inherited. JSON strings contain numeric SID values only. Require the current per-user identity
  as owner, a protected root and full control for that identity. Allow ACEs may
  name only that owner, LocalSystem or Administrators. This is not a service
  account/machine-wide implementation. Inspection failures block preflight.
- macOS: require the unprivileged current UID, directories exactly `0700`,
  files exactly `0600`, and **no extended ACLs**, inspected with `/bin/ls -lde`.
  POSIX mode bits alone must not be mistaken for complete macOS privacy.
- Utility calls have a 10-second timeout and bounded output. Error messages
  do not expose raw ACLs, subprocess errors, secret contents or secret names.

`src/native-identity.ts` and `src/native-generation.ts` add a separate candidate
for private immutable credential/TLS generations and one-record transactional
selection. See [its contract and qualification limits](native-identity.md).
This does not change backend eligibility.

The separate [development worker](native-worker.md) now connects generation
transactions to an explicitly supplied binary, MQTT readiness and normal
shutdown. It is not a managed/qualified backend or an unattended service.

This is a read-only snapshot, **not race-free startup admission**. The separate
candidate `src/native-state.ts` adds scoped cooperative ownership and private
single-file writes; see [its contract and limits](native-state.md). It is not
wired to a launcher, identity rotation or permission provisioner. A future launcher must repeat checks while holding exclusive
ownership. Do not call the Linux CLI/identity transaction helpers with native
paths. Candidate permissions may only be provisioned by a separately authorized
host owner; the inspector never silently repairs them.

Tests provision and modify ACLs **only on newly created disposable fixture
directories**. They do not change project, account, real-home or system ACLs.
The dedicated `MQTT native configuration` CI matrix checks Windows, macOS Apple
Silicon and macOS Intel; green source tests do not qualify a broker binary.

## Input contract

Example shape only (placeholders are intentionally not buildable):

```json
{
  "schema_version": 1,
  "platform": "windows",
  "arch": "x64",
  "source_revision": "<40 lowercase hex source commit>",
  "versions": {
    "node": "<exact maintained 24.x.y>",
    "mosquitto": "2.0.22",
    "openssl": "<exact reviewed runtime version>"
  },
  "files": [
    {
      "path": "bin/mosquitto.exe",
      "sha256": "<64 lowercase hex>",
      "source_url": "https://mosquitto.org/files/binary/",
      "license": "licenses/mosquitto.txt"
    }
  ]
}
```

Include every required file and every dependent DLL/dylib, runtime dependency
and license from the actual reviewed build. On macOS binaries use no `.exe`
suffix. Universal binaries must be explicitly thinned upstream, not silently
selected by the packager. URLs with embedded credentials or query strings are
rejected. No automated license-compliance or dependency-completeness claim is
made merely because a license file exists.

```bash
python scripts/package_mqtt_native.py --staging /absolute/private/staging --output /absolute/private/output/mqtt-candidate.zip
python -m unittest discover -s tests -p 'test_mqtt_native_bundle.py'
```

Paths must be appropriate for the build host; the output parent must already
exist and the ZIP must be outside staging. A bundle must not be fed to Core or
Chief as an executable artifact.

## Remaining implementation and gates

1. **Reproducible real binaries:** select exact maintained Node/OpenSSL patches,
   obtain/build pinned Mosquitto with trusted source hashes, inspect complete
   native dependency closure and licensing, and record actual architecture
   availability. Do not run a vendor installer or replace host OpenSSL.
2. **Native configuration integration:** planning and read-only permission
   inspection are implemented separately above. Wire them into a future
    governed launcher using the separately tested ownership/private-write
    foundation; do not
   bypass preflight or reuse the Linux CLI transaction model. Container behavior
   must remain unchanged.
3. **Identity and TLS:** port candidate/commit/rollback identity handling without
   shell helpers or Unix symlink assumptions. Keep password hashing out of
   command arguments/logs, preserve principal ACLs, and provision Windows DACLs
   or macOS POSIX state permissions. Permission failure must block startup.
4. **Lifecycle:** implement the governed host worker, bounded startup/readiness,
   exclusive state ownership, process-tree containment, graceful persistence,
   crash recovery and rollback. No orphan broker, Windows service installation
   or implicit machine-wide state.
5. **Device-free real-broker qualification:** approved isolated loopback
   fixtures for authentication/TLS, forbidden topics, durable sessions, restart,
   malformed config, occupied ports and cleanup on each claimed OS/architecture.
   Mock/header tests are not substitutes.
6. **Admission and distribution:** signed artifact identity, full SBOM,
   provenance and Chief lifecycle integration. Only then consider separately
   reviewed manifest/artifact declarations; candidate status remains unchanged.

This slice intentionally does not port the Linux shell entrypoint by executing
it on Windows or by weakening the existing secret-path restrictions.
