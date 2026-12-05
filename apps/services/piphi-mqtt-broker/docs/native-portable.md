# Portable native development package

Docker remains the intended default deployment. This optional developer package
is a self-contained folder/ZIP: Node, Mosquitto, runtime DLLs, compiled PiPhi
worker and MQTT JavaScript dependencies. It installs nothing, changes no PATH,
registers no service and does not enable a managed backend.

For a Windows development bundle, the launcher lives at `app/start-native.cmd`:

When preparing staging inputs, copy `scripts/start-native.cmd` to that location
and include it in the assembler's hash/source/license inventory alongside the
compiled modules and complete production `node_modules` closure. It is not
generated or downloaded by the inert assembler.

```text
app\start-native.cmd --help
app\start-native.cmd --state-root C:\private\broker-one --port 1884
```

Supply credentials through the existing private secret-file configuration,
not command-line passwords. The instance root must already be privately
provisioned; the launcher never repairs or overwrites an existing setup. Use a
different root and port for each instance. `--port` explicitly overrides a
process-level `PORT`/`MQTT_PORT`.

The launcher uses the included Node executable, resolves Mosquitto from
`bundle-manifest.json` and checks its pinned file hash. No separate Node or
Mosquitto installation is needed. The manifest is developer-supplied metadata,
not a signature or an independent trust anchor; editing it is not artifact
admission. External-binary development mode remains available.

The staging/ZIP assembler still requires explicit file hashes, public source
URLs and bundled license references. Its `signed`, `runtime_qualified` and
`installable` flags remain false. Local private development builds must not be
presented as redistributable releases: publisher signing, third-party license
closure and PiPhi's redistribution terms remain release work.

The package must contain no private instance state, credentials, certificates
or persistence files. Those remain outside the program folder under the user's
chosen state root. Removing the program folder is not permission to delete
instance data.

## Offline staging and dependency audit

Run from the monorepo root, using Python 3.12 or later:

```text
python scripts/stage_mqtt_native.py --spec C:\private\mqtt-inputs.json --audit
python scripts/stage_mqtt_native.py --spec C:\private\mqtt-inputs.json --output C:\private\new-staging
python scripts/package_mqtt_native.py --staging C:\private\new-staging --output C:\private\mqtt-candidate.zip
```

The new staging directory and archive must not already exist. Audit mode writes
only JSON to stdout and exits 1 when it finds blockers; it creates no staging
directory. The tools never install dependencies, download inputs, run package
scripts or execute supplied binaries. Prepare the existing installed app tree,
its build output, native payload and original notice files separately.

The first staging target is **Windows x64**. This does not remove the assembler's
other targets or qualify a macOS/Windows ARM64 runtime.

### Input specification

The JSON object has exactly these fields:

| Field | Input |
| --- | --- |
| `schema_version` | `1` |
| `platform`, `arch` | `"windows"`, `"x64"` |
| `source_revision` | Full 40-character PiPhi commit hash, not a branch |
| `versions` | Exact `node` 24.x, `mosquitto` 2.0.22 and `openssl` versions |
| `app_root` | Absolute built app directory with `package.json`, lockfile v3, `dist/src`, `scripts/start-native.cmd` and installed `node_modules` |
| `native_files` | Explicit binary entries described below; no installers |
| `licenses` | Named collections of original license/notice files described below |
| `app_license` | Key in `licenses` for PiPhi's actual terms; `null` reports a blocker |
| `system_dlls` | Explicit subset of the in-box Windows DLL names in the staging tool; VC redistributables are not system exceptions |
| `npm_notices` | Usually `{}`; optionally maps an installed package path to a supplied `licenses` key |

A native entry looks like this (replace the example path, URL and hash with
the actual reviewed inputs):

```json
{
  "input": "C:/private/payload/mosquitto.exe",
  "name": "mosquitto.exe",
  "sha256": "<64 lowercase hex characters>",
  "source_url": "https://mosquitto.org/files/binary/win64/mosquitto-2.0.22-install-windows-x64.exe",
  "license": "mosquitto"
}
```

Include `node.exe`, `mosquitto.exe`, `mosquitto_passwd.exe` and every required
non-system DLL, with the right file name and architecture. Native hashes are
checked before staging. Sources must be public HTTPS URLs without credentials,
queries or fragments.

Each `licenses` value has a `files` array, for example:

```json
{
  "mosquitto": {
    "files": [
      {"input": "C:/private/payload/edl-v10", "source_url": "https://github.com/eclipse-mosquitto/mosquitto/tree/v2.0.22"},
      {"input": "C:/private/payload/NOTICE.md", "source_url": "https://github.com/eclipse-mosquitto/mosquitto/tree/v2.0.22"}
    ]
  }
}
```

Include all applicable notices for each component, not merely a license
identifier. The tool preserves supplied notice bytes, including original
NUL-terminated Microsoft RTF. A notice mapping records its presence; it does
not decide whether its terms grant the intended redistribution rights.

### What is checked

- Production npm packages come from the existing lockfile; installed package
  names, versions and dependency declarations must match. Runtime dependency
  edges resolve to the nearest locked production package, including required
  peers; absent optional peers are recorded without making them mandatory.
  Nested packages keep their paths. Development
  trees, npm `.bin` links and unlisted nested packages are not copied implicitly.
- Package files, source URLs and notice mappings are inventoried. Missing
  notice files are blockers unless an explicit supplied mapping resolves them.
  The lockfile's npm tarball integrity is **declared only**: installed-file
  hashing does not prove that tarball was originally verified.
- PE headers, normal imports and delay imports are read without loading native
  code. Imports must resolve to the supplied payload, declared in-box Windows
  components, or separately identified Windows API-set contracts.
- This is a **static import audit**, not proof of dynamic plugin/OpenSSL-provider
  loading, OS API-set availability, signatures or build provenance. Do not
  enable arbitrary plugins based on this report.
- Inputs with unsafe paths, case aliases, hard links or reparse points are
  rejected. Portable interior spaces in npm file names are retained; trailing
  spaces, traversal and reserved Windows names remain rejected.
- Staging writes a sorted `bundle-input.json` and
  `app/dependency-inventory.json`; repeated identical inputs produce identical
  inventories and assembler ZIP bytes. Existing staging trees are never merged
  or overwritten. If an I/O failure leaves a partial new tree, retain it for
  diagnosis and retry using a new output path.

The installed tree, compiled modules and declared source revision remain
explicit build inputs, not independently attested provenance. These tools do
not change `signed`, `runtime_qualified` or `installable` to true.

### Current real Windows input audit

The December 2026 local audit inventoried 46 production npm packages / 1,421
files, all with shipped notice files. The selected native files were Node,
Mosquitto, the password utility, OpenSSL's two DLLs, libwebsockets, libuv, zlib and
the VC runtime. Unneeded client libraries, plugins and installer executables
were not added to the payload.

The audit caught `vcruntime140.dll` missing from the original extracted Mosquitto
folder, despite successful runs on a machine that already had it installed.
Its x64 bytes and original license RTF were extracted from the supplied
redistributable's cabinets **without executing the installer**. With that
explicit input, the static native import audit has no missing dependencies.

Original notices were supplied from Node's LICENSE, Mosquitto's license/notice
files, OpenSSL 3.5.0, libwebsockets 4.3.5, libuv 1.51.0, zlib 1.3.1 and the
Microsoft payload. Version-resource/string observations and source-tag notices
are not publisher attestations or a legal redistribution review.

PiPhi application redistribution terms are still absent. Therefore the real
input audit reports a blocker and **does not produce a redistributable bundle**.
The previous private portable runtime test remains development evidence only;
it is not presented as a newly assembled, signed or release-approved artifact.
