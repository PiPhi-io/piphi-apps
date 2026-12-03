# Native packaging: first implementation slice

Catalog recommendations merged in Apps PR #183 as
`67534db9c9a538d62405313b4a2dfd124a9f24e0`. This follow-up starts an
**inert candidate bundle assembler**, not a native installer or runnable worker.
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
2. **Native configuration:** replace `/mosquitto` and `/run/secrets` assumptions
   with confined per-instance host roots; reject traversal/symlink escapes and
   configuration-line injection. Default to loopback unless explicit binding
   policy permits LAN exposure. Keep anonymous access forbidden and plaintext
   opt-in. Container configuration behavior must stay unchanged.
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
